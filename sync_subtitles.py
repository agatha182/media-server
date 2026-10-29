#!/usr/bin/env python3
"""
sync_subtitles.py - Synchronize external subtitles (e.g. PT-BR) to internal video subtitle timing.

OVERVIEW:
  This script extracts the internal subtitle stream from a video (or uses a reference SRT)
  which has frame-accurate timing matching the audio/video release, and aligns the
  timestamps of each dialogue cue in an external translation (e.g., .pt-BR.srt).

  Features:
  - Robust coarse-sync detection (global offset & framerate drift e.g. 23.976 <-> 25 fps).
  - Global monotonic sequence alignment via Dynamic Programming (1:1, 1:N, N:1, skips).
  - Perfect handling of merged lines (1:N spans entire EN dialogue range, no early cutoffs).
  - Proportional division of split lines (N:1) with minimum display duration.
  - Classification and protection for on-screen text (e.g. '30 HORAS ANTES') and credits.
  - Preserves untranslated foreign dialogue (e.g. Spanish scenes) using local offset interpolation.
  - Overlap resolution without collapsing cues into 500ms fragments.
  - Structured reporting (--report, --dry-run) ideal for review and automated AI agents.
  - Automatic backup creation (.bak) before writing changes.

USAGE:
  1. Auto mode with an MKV file:
     python3 sync_subtitles.py --mkv "path/to/video.mkv" --sub "path/to/video.pt-BR.srt"

  2. Manual mode with reference SRT:
     python3 sync_subtitles.py --ref "path/to/internal_en.srt" --sub "path/to/video.pt-BR.srt"

  3. Dry-run inspection with report:
     python3 sync_subtitles.py --mkv "video.mkv" --sub "sub.pt-BR.srt" --dry-run --report
"""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata


# ==============================================================================
# 1. PARSING & FORMATTING HELPERS
# ==============================================================================

def to_ms(t_str):
    """Converts 'HH:MM:SS,mmm' or 'HH:MM:SS.mmm' to integer milliseconds."""
    t_str = t_str.strip().replace(".", ",")
    parts = t_str.split(":")
    h = int(parts[0])
    m = int(parts[1])
    s_parts = parts[2].split(",")
    s = int(s_parts[0])
    ms = int(s_parts[1]) if len(s_parts) > 1 else 0
    return h * 3600000 + m * 60000 + s * 1000 + ms


def ms_to_srt(ms):
    """Converts integer milliseconds to SRT timestamp 'HH:MM:SS,mmm'."""
    ms = max(0, int(ms))
    h = ms // 3600000
    ms %= 3600000
    m = ms // 60000
    ms %= 60000
    s = ms // 1000
    ms %= 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def parse_srt(path):
    """Parses an SRT file with encoding detection and newline normalization."""
    raw = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            with open(path, "r", encoding=enc) as f:
                raw = f.read()
            break
        except UnicodeDecodeError:
            continue

    if raw is None:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            raw = f.read()

    # Normalize line endings
    content = raw.replace("\r\n", "\n").replace("\r", "\n")
    entries = []
    blocks = re.split(r"\n\s*\n", content.strip())

    for b in blocks:
        lines = [l.strip() for l in b.strip().split("\n") if l.strip()]
        if len(lines) >= 2:
            time_idx = 1 if "-->" in lines[1] else (2 if len(lines) > 2 and "-->" in lines[2] else -1)
            if time_idx != -1:
                start_str, end_str = lines[time_idx].split("-->")
                start_str = start_str.strip()
                end_str = end_str.strip()
                text = "\n".join(lines[time_idx + 1 :])
                idx_val = int(lines[0]) if lines[0].isdigit() else len(entries) + 1
                entries.append({
                    "index": idx_val,
                    "start": start_str,
                    "end": end_str,
                    "start_ms": to_ms(start_str),
                    "end_ms": to_ms(end_str),
                    "text": text.strip(),
                })
    return entries


def write_srt(entries, out_path):
    """Writes subtitle entries to an SRT file in standard format."""
    with open(out_path, "w", encoding="utf-8") as f:
        for idx, entry in enumerate(entries, 1):
            f.write(f"{idx}\n")
            f.write(f"{entry['start']} --> {entry['end']}\n")
            f.write(f"{entry['text']}\n\n")


# ==============================================================================
# 2. CUE CLASSIFICATION & TEXT NORMALIZATION
# ==============================================================================

def is_sdh_only(text):
    """Returns True if the subtitle line contains only sound/music descriptions."""
    clean = re.sub(r"\[.*?\]|\(.*?\)|♪.*?♪", "", text).strip()
    return len(clean) == 0


def clean_text_for_comparison(text):
    """Strips formatting tags, speaker names, and punctuation for token comparison."""
    # Strip HTML tags
    t = re.sub(r"<[^>]+>", "", text)
    # Strip bracketed speaker names or sound effects e.g. [Hen], [Chim]
    t = re.sub(r"\[.*?\]|\(.*?\)|♪.*?♪", "", t)
    # Normalize unicode accents
    t = "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")
    # Clean dialogue dashes and punctuation
    t = re.sub(r"^[-\s]+", "", t, flags=re.MULTILINE)
    t = re.sub(r"[^\w\s]", " ", t)
    return t.lower().strip()


def extract_key_tokens(text):
    """Extracts numbers and capitalized entity tokens that often survive translation."""
    raw_tokens = re.findall(r"\b(?:\d+|[A-Z][a-z]{2,})\b", text)
    return set(tok.lower() for tok in raw_tokens)


def is_credit(text):
    """Detects translator, sync, or release credit lines."""
    patterns = [
        r"\blegenda[s]?\b",
        r"\badapta[cç][aã]o\b",
        r"\brevis[aã]o\b",
        r"\bsincronia\b",
        r"\btraduc[aã]o\b",
        r"\bopensubtitles\b",
        r"\brip\b",
        r"[\w\.-]+@[\w\.-]+\.\w+",
        r"\btranslat(?:ed|ion)\b",
    ]
    t_lower = text.lower()
    return any(re.search(p, t_lower) for p in patterns)


def is_onscreen_text(text):
    """Detects on-screen title cards, times, and location banners."""
    clean = re.sub(r"<[^>]+>", "", text).strip()
    # Check for phrases like '30 HORAS ANTES', 'TRÊS DIAS ANTES', 'PERIGO', etc.
    banner_patterns = [
        r"^\d+\s+(?:horas?|dias?|anos?|meses|minutos?)\s+antes",
        r"^(?:tr[eê]s|dois|duas|quatro|cinco)\s+dias?\s+antes",
        r"^(?:perigo|sa[ií]da|desconectado|propriedade privada)",
    ]
    t_lower = clean.lower()
    if any(re.search(p, t_lower) for p in banner_patterns):
        return True

    # If short, fully uppercase, without typical dialogue punctuation
    words = clean.split()
    if 1 <= len(words) <= 5 and clean.isupper() and not any(c in clean for c in "?!,-:"):
        return True

    return False


# ==============================================================================
# 3. COARSE SYNCHRONIZATION (OFFSET & DRIFT ESTIMATION)
# ==============================================================================

def estimate_coarse_offset(pt_cues, ref_cues, search_range_sec=180):
    """
    Estimates global time offset (and framerate drift slope) between PT and REF.
    Uses sweep-line interval correlation on active dialogue spans.
    Returns (offset_ms, drift_slope).
    """
    pt_intervals = [
        (p.get("start_ms", to_ms(p["start"])), p.get("end_ms", to_ms(p["end"])))
        for p in pt_cues
        if not is_credit(p["text"]) and not is_onscreen_text(p["text"])
    ]
    ref_intervals = [
        (r.get("start_ms", to_ms(r["start"])), r.get("end_ms", to_ms(r["end"])))
        for r in ref_cues
        if not is_sdh_only(r["text"])
    ]

    if not pt_intervals or not ref_intervals:
        return 0.0, 1.0

    # Step 1: Coarse grid search for best offset
    best_offset = 0
    best_score = -1

    # Sample intervals down to speed up sweep if large
    pt_sample = pt_intervals[::2] if len(pt_intervals) > 300 else pt_intervals
    ref_sample = ref_intervals[::2] if len(ref_intervals) > 300 else ref_intervals

    # Search in 500ms steps, then refine in 50ms steps
    for step, r_range in [(500, search_range_sec * 1000), (50, 2000)]:
        start_search = best_offset - r_range if step == 50 else -r_range
        end_search = best_offset + r_range if step == 50 else r_range

        curr_offset = start_search
        while curr_offset <= end_search:
            score = 0
            # Sweep overlap score
            ref_idx = 0
            len_ref = len(ref_sample)
            for p_s, p_e in pt_sample:
                shifted_s = p_s + curr_offset
                shifted_e = p_e + curr_offset
                while ref_idx < len_ref and ref_sample[ref_idx][1] < shifted_s:
                    ref_idx += 1
                k = ref_idx
                while k < len_ref and ref_sample[k][0] <= shifted_e:
                    overlap = max(0, min(shifted_e, ref_sample[k][1]) - max(shifted_s, ref_sample[k][0]))
                    score += overlap
                    k += 1
            if score > best_score:
                best_score = score
                best_offset = curr_offset
            curr_offset += step

    # Step 2: Linear regression for framerate drift (Theil-Sen robust estimator)
    # Match pairs that fall within 800ms of each other at best_offset
    matched_pairs = []
    r_idx = 0
    len_r = len(ref_intervals)
    for p_s, p_e in pt_intervals:
        sh_s = p_s + best_offset
        while r_idx < len_r and ref_intervals[r_idx][1] < sh_s - 1000:
            r_idx += 1
        k = r_idx
        while k < len_r and ref_intervals[k][0] <= sh_s + 1000:
            diff = abs(ref_intervals[k][0] - sh_s)
            if diff <= 800:
                matched_pairs.append((p_s, ref_intervals[k][0]))
                break
            k += 1

    slope = 1.0
    final_offset = float(best_offset)

    if len(matched_pairs) >= 20:
        # Check slopes between pairs spaced at least 5 minutes apart
        slopes = []
        for i in range(len(matched_pairs)):
            for j in range(i + 10, len(matched_pairs), 15):
                dx = matched_pairs[j][0] - matched_pairs[i][0]
                dy = matched_pairs[j][1] - matched_pairs[i][1]
                if dx >= 300000:  # 5 minutes
                    s = dy / dx
                    # Sensible framerate drift range (e.g. 23.976/24/25 fps)
                    if 0.94 <= s <= 1.06:
                        slopes.append(s)
        if slopes:
            slopes.sort()
            slope = slopes[len(slopes) // 2]
            # Recalculate intercept with median slope
            intercepts = [y - slope * x for x, y in matched_pairs]
            intercepts.sort()
            final_offset = intercepts[len(intercepts) // 2]

    # If offset and slope are negligible, clamp to identity
    if abs(slope - 1.0) < 0.0005 and abs(final_offset) < 100:
        slope = 1.0
        final_offset = 0.0

    return final_offset, slope


# ==============================================================================
# 4. MONOTONIC DYNAMIC PROGRAMMING FINE ALIGNMENT
# ==============================================================================

def compute_step_cost(p_cues, r_cues, coarse_offset, coarse_slope):
    """
    Computes cost of aligning group p_cues (1..3) to r_cues (1..3).
    Lower cost = higher confidence match. Returns float('inf') if invalid.
    """
    p_orig_start = p_cues[0]["start_ms"]
    p_orig_end = p_cues[-1]["end_ms"]
    p_start = p_orig_start * coarse_slope + coarse_offset
    p_end = p_orig_end * coarse_slope + coarse_offset

    r_start = r_cues[0]["start_ms"]
    r_end = r_cues[-1]["end_ms"]
    r_dur = r_end - r_start

    # Hard boundary constraint: a dialogue cue never drifts > 2500ms from its reference audio
    if abs(p_start - r_start) > 2500 or abs(p_end - r_end) > 2500:
        return float("inf")

    # Additional constraint for splits: an EN cue must be long enough to be split
    if len(p_cues) == 2 and len(r_cues) == 1:
        if r_dur < 1400:
            return float("inf")
    elif len(p_cues) == 3 and len(r_cues) == 1:
        if r_dur < 2200:
            return float("inf")

    time_diff = abs(p_start - r_start) + abs(p_end - r_end)

    # Structural prior: 1:1 is standard; penalize multi-cue operations slightly
    struct_penalty = 0.0
    if len(p_cues) > 1 and len(r_cues) == 1:
        struct_penalty = 800.0 * (len(p_cues) - 1)
    elif len(p_cues) == 1 and len(r_cues) > 1:
        struct_penalty = 300.0 * (len(r_cues) - 1)

    # Text length ratio cost (Gale-Church model)
    p_len = max(sum(len(p["text"]) for p in p_cues), 1)
    r_len = max(sum(len(r["text"]) for r in r_cues), 1)
    ratio = p_len / r_len
    len_penalty = abs(math.log(max(ratio / 1.15, 0.01))) * 1200

    # Token bonus (names, numbers)
    p_tokens = set()
    for p in p_cues:
        p_tokens.update(extract_key_tokens(p["text"]))

    r_tokens = set()
    for r in r_cues:
        r_tokens.update(extract_key_tokens(r["text"]))

    shared = len(p_tokens.intersection(r_tokens))
    token_bonus = min(shared * 1200, 3600)

    return max(0.0, time_diff + struct_penalty + len_penalty - token_bonus)


def align_subtitles(pt_entries, ref_entries, enable_coarse_sync=True):
    """
    Aligns pt_entries with ref_entries using dynamic programming.
    Returns (aligned_entries, report_dict).
    """
    # Ensure start_ms and end_ms exist
    for p in pt_entries:
        if "start_ms" not in p:
            p["start_ms"] = to_ms(p["start"])
        if "end_ms" not in p:
            p["end_ms"] = to_ms(p["end"])

    for r in ref_entries:
        if "start_ms" not in r:
            r["start_ms"] = to_ms(r["start"])
        if "end_ms" not in r:
            r["end_ms"] = to_ms(r["end"])

    # 1. Filter and classify
    pt_classified = []
    for p in pt_entries:
        item = dict(p)
        item["is_credit"] = is_credit(item["text"])
        item["is_onscreen"] = is_onscreen_text(item["text"])
        pt_classified.append(item)

    pt_dia = [p for p in pt_classified if not p["is_credit"] and not p["is_onscreen"]]
    ref_dia = [r for r in ref_entries if not is_sdh_only(r["text"])]

    # 2. Coarse sync
    if enable_coarse_sync:
        offset_ms, slope = estimate_coarse_offset(pt_dia, ref_dia)
    else:
        offset_ms, slope = 0.0, 1.0

    M = len(pt_dia)
    N = len(ref_dia)

    # 3. Dynamic Programming Table
    # dp[i][j] stores (min_cost, prev_i, prev_j, move_type)
    SKIP_P_COST = 3200.0   # Cost to skip a PT line (e.g. Spanish dialogue)
    SKIP_R_COST = 3000.0   # Cost to skip an EN line

    dp = {}
    dp[(0, 0)] = (0.0, None, None, "start")

    # Estimate expected index mapping ratio
    idx_ratio = N / max(M, 1)

    for i in range(M + 1):
        expected_j = int(i * idx_ratio)
        j_min = max(0, expected_j - 45)
        j_max = min(N, expected_j + 45)

        for j in range(j_min, j_max + 1):
            if (i, j) not in dp:
                continue
            curr_cost = dp[(i, j)][0]

            # Move: Skip PT (1:0)
            if i < M:
                c = curr_cost + SKIP_P_COST
                nxt = (i + 1, j)
                if nxt not in dp or c < dp[nxt][0]:
                    dp[nxt] = (c, i, j, "1:0")

            # Move: Skip EN (0:1)
            if j < N:
                c = curr_cost + SKIP_R_COST
                nxt = (i, j + 1)
                if nxt not in dp or c < dp[nxt][0]:
                    dp[nxt] = (c, i, j, "0:1")

            # Move: 1:1
            if i < M and j < N:
                cost = compute_step_cost([pt_dia[i]], [ref_dia[j]], offset_ms, slope)
                if cost != float("inf"):
                    c = curr_cost + cost
                    nxt = (i + 1, j + 1)
                    if nxt not in dp or c < dp[nxt][0]:
                        dp[nxt] = (c, i, j, "1:1")

            # Move: 1:2 (PT merged 2 EN lines)
            if i < M and j + 1 < N:
                cost = compute_step_cost([pt_dia[i]], [ref_dia[j], ref_dia[j + 1]], offset_ms, slope)
                if cost != float("inf"):
                    c = curr_cost + cost
                    nxt = (i + 1, j + 2)
                    if nxt not in dp or c < dp[nxt][0]:
                        dp[nxt] = (c, i, j, "1:2")

            # Move: 1:3 (PT merged 3 EN lines)
            if i < M and j + 2 < N:
                cost = compute_step_cost([pt_dia[i]], [ref_dia[j], ref_dia[j + 1], ref_dia[j + 2]], offset_ms, slope)
                if cost != float("inf"):
                    c = curr_cost + cost
                    nxt = (i + 1, j + 3)
                    if nxt not in dp or c < dp[nxt][0]:
                        dp[nxt] = (c, i, j, "1:3")

            # Move: 2:1 (EN line split into 2 PT lines)
            if i + 1 < M and j < N:
                cost = compute_step_cost([pt_dia[i], pt_dia[i + 1]], [ref_dia[j]], offset_ms, slope)
                if cost != float("inf"):
                    c = curr_cost + cost
                    nxt = (i + 2, j + 1)
                    if nxt not in dp or c < dp[nxt][0]:
                        dp[nxt] = (c, i, j, "2:1")

            # Move: 3:1 (EN line split into 3 PT lines)
            if i + 2 < M and j < N:
                cost = compute_step_cost([pt_dia[i], pt_dia[i + 1], pt_dia[i + 2]], [ref_dia[j]], offset_ms, slope)
                if cost != float("inf"):
                    c = curr_cost + cost
                    nxt = (i + 3, j + 1)
                    if nxt not in dp or c < dp[nxt][0]:
                        dp[nxt] = (c, i, j, "3:1")

    # 4. Backtrack alignment path
    target_state = (M, N)
    if target_state not in dp:
        # Fallback to closest reached terminal state
        best_state = max(dp.keys(), key=lambda s: (s[0] + s[1], -dp[s][0]))
        target_state = best_state

    path = []
    curr = target_state
    while curr in dp and dp[curr][3] != "start":
        cost, pi, pj, move = dp[curr]
        path.append((curr[0], curr[1], pi, pj, move))
        curr = (pi, pj)
    path.reverse()

    # 5. Assign synchronized timestamps
    matched_anchors = []  # List of (pt_orig_ms, target_start_ms, target_end_ms)
    pt_dia_results = {}
    flagged_cues = []

    move_counts = {"1:1": 0, "1:N": 0, "N:1": 0, "1:0": 0, "0:1": 0}

    for curr_i, curr_j, pi, pj, move in path:
        if move == "1:1":
            move_counts["1:1"] += 1
            p = pt_dia[pi]
            r = ref_dia[pj]
            p["synced_start_ms"] = r["start_ms"]
            p["synced_end_ms"] = r["end_ms"]
            p["synced_start"] = r["start"]
            p["synced_end"] = r["end"]
            p["move_type"] = "1:1"
            matched_anchors.append((p["start_ms"], r["start_ms"], r["end_ms"]))
            pt_dia_results[p["index"]] = p

        elif move in ("1:2", "1:3"):
            move_counts["1:N"] += 1
            p = pt_dia[pi]
            r_first = ref_dia[pj]
            r_last = ref_dia[curr_j - 1]
            p["synced_start_ms"] = r_first["start_ms"]
            p["synced_end_ms"] = r_last["end_ms"]
            p["synced_start"] = r_first["start"]
            p["synced_end"] = r_last["end"]
            p["move_type"] = move
            matched_anchors.append((p["start_ms"], r_first["start_ms"], r_last["end_ms"]))
            pt_dia_results[p["index"]] = p

        elif move in ("2:1", "3:1"):
            move_counts["N:1"] += 1
            p_slice = [pt_dia[k] for k in range(pi, curr_i)]
            r = ref_dia[pj]
            total_start = r["start_ms"]
            total_end = r["end_ms"]
            total_dur = max(total_end - total_start, 800 * len(p_slice))

            # Split proportionally by character length
            total_chars = max(sum(len(p["text"]) for p in p_slice), 1)
            curr_s = total_start
            for idx_k, p in enumerate(p_slice):
                frac = len(p["text"]) / total_chars
                dur = int(total_dur * frac)
                # Ensure minimum 800ms duration per cue if possible
                dur = max(dur, 800)
                if idx_k == len(p_slice) - 1 or curr_s + dur >= total_end:
                    curr_e = total_end
                else:
                    curr_e = curr_s + dur

                p["synced_start_ms"] = curr_s
                p["synced_end_ms"] = max(curr_e, curr_s + 800)
                p["synced_start"] = ms_to_srt(p["synced_start_ms"])
                p["synced_end"] = ms_to_srt(p["synced_end_ms"])
                p["move_type"] = move
                matched_anchors.append((p["start_ms"], p["synced_start_ms"], p["synced_end_ms"]))
                pt_dia_results[p["index"]] = p
                curr_s = curr_e + 20

        elif move == "1:0":
            # PT line skipped (e.g. Spanish dialogue)
            move_counts["1:0"] += 1
            p = pt_dia[pi]
            p["move_type"] = "1:0"
            pt_dia_results[p["index"]] = p

        elif move == "0:1":
            move_counts["0:1"] += 1

    # 6. Shift unmatched dialogue and on-screen/credit cues via local offset interpolation
    def get_local_shift(orig_ms):
        if not matched_anchors:
            return offset_ms
        # Binary search for closest anchor
        left = 0
        right = len(matched_anchors) - 1
        while left <= right:
            mid = (left + right) // 2
            if matched_anchors[mid][0] < orig_ms:
                left = mid + 1
            else:
                right = mid - 1

        if left == 0:
            return matched_anchors[0][1] - matched_anchors[0][0]
        if left >= len(matched_anchors):
            return matched_anchors[-1][1] - matched_anchors[-1][0]

        a1 = matched_anchors[left - 1]
        a2 = matched_anchors[left]
        # Linear interpolation
        t = (orig_ms - a1[0]) / max(a2[0] - a1[0], 1)
        shift1 = a1[1] - a1[0]
        shift2 = a2[1] - a2[0]
        return shift1 + t * (shift2 - shift1)

    final_entries = []
    for p in pt_classified:
        idx = p["index"]
        if idx in pt_dia_results and "synced_start_ms" in pt_dia_results[idx]:
            item = pt_dia_results[idx]
        else:
            # Unmatched dialogue, on-screen text, or credit
            local_shift = get_local_shift(p["start_ms"])
            dur = p["end_ms"] - p["start_ms"]
            new_s = max(0, int(p["start_ms"] + local_shift))
            new_e = new_s + dur
            item = dict(p)
            item["synced_start_ms"] = new_s
            item["synced_end_ms"] = new_e
            item["synced_start"] = ms_to_srt(new_s)
            item["synced_end"] = ms_to_srt(new_e)
            item["move_type"] = "interpolated"
            if p.get("is_onscreen"):
                item["move_type"] = "onscreen_shifted"
            elif p.get("is_credit"):
                item["move_type"] = "credit_shifted"

        final_entries.append({
            "index": idx,
            "start": item["synced_start"],
            "end": item["synced_end"],
            "start_ms": item["synced_start_ms"],
            "end_ms": item["synced_end_ms"],
            "text": item["text"],
            "move_type": item.get("move_type", "unknown"),
        })

    # 7. Post-Cleanup: prevent overlaps and enforce minimum durations
    final_entries.sort(key=lambda x: x["start_ms"])

    for i in range(len(final_entries)):
        curr = final_entries[i]
        # Minimum duration: at least 800ms
        if curr["end_ms"] - curr["start_ms"] < 800:
            curr["end_ms"] = curr["start_ms"] + 800
            curr["end"] = ms_to_srt(curr["end_ms"])

        if i > 0:
            prev = final_entries[i - 1]
            if curr["start_ms"] < prev["end_ms"]:
                # Overlap! Split difference at midpoint, keeping gap if possible
                overlap = prev["end_ms"] - curr["start_ms"]
                mid = (prev["end_ms"] + curr["start_ms"]) // 2
                prev["end_ms"] = max(prev["start_ms"] + 800, mid - 10)
                curr["start_ms"] = max(prev["end_ms"] + 10, mid + 10)
                if curr["end_ms"] <= curr["start_ms"]:
                    curr["end_ms"] = curr["start_ms"] + 800
                prev["end"] = ms_to_srt(prev["end_ms"])
                curr["start"] = ms_to_srt(curr["start_ms"])
                curr["end"] = ms_to_srt(curr["end_ms"])

    # Renumber sequentially
    for idx, e in enumerate(final_entries, 1):
        e["index"] = idx

    # 8. Build structured report
    report = {
        "coarse_offset_ms": round(offset_ms, 2),
        "coarse_drift_slope": round(slope, 6),
        "total_target_cues": len(pt_entries),
        "total_reference_cues": len(ref_entries),
        "aligned_cues": len(final_entries),
        "move_counts": move_counts,
        "exact_reference_boundary_matches": sum(
            1 for f in final_entries
            if any(f["start"] == r["start"] and f["end"] == r["end"] for r in ref_entries)
        ),
    }

    return final_entries, report


# ==============================================================================
# 5. EXTRACTION & CLI RUNNER
# ==============================================================================

def extract_internal_srt(mkv_path, stream_idx=0):
    """Extracts internal subtitle track from MKV using ffmpeg."""
    tmp = tempfile.NamedTemporaryFile(suffix=".srt", delete=False)
    tmp.close()
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-i",
        mkv_path,
        "-map",
        f"0:s:{stream_idx}",
        "-c:s",
        "copy",
        tmp.name,
    ]
    subprocess.run(cmd, check=True)
    return tmp.name


def main():
    parser = argparse.ArgumentParser(
        description="Sync external subtitles to internal English / reference video subtitles."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--mkv", help="Path to MKV file with internal subtitle stream")
    group.add_argument("--ref", help="Path to reference SRT file with accurate timestamps")

    parser.add_argument("--sub", required=True, help="Path to external target subtitle file (.srt)")
    parser.add_argument(
        "--stream-idx", type=int, default=0, help="Internal subtitle stream index (default: 0)"
    )
    parser.add_argument("--output", help="Output path (defaults to overwriting --sub)")
    parser.add_argument(
        "--no-backup", action="store_true", help="Do not create a .bak file before overwriting"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Perform alignment and show report without saving changes"
    )
    parser.add_argument(
        "--report", action="store_true", help="Output detailed JSON synchronization report"
    )
    parser.add_argument(
        "--no-coarse-sync", action="store_true", help="Disable global offset / framerate drift detection"
    )

    args = parser.parse_args()

    if not os.path.exists(args.sub):
        print(f"Error: Target subtitle file not found: {args.sub}", file=sys.stderr)
        sys.exit(1)

    ref_tmp = None
    if args.mkv:
        if not os.path.exists(args.mkv):
            print(f"Error: MKV file not found: {args.mkv}", file=sys.stderr)
            sys.exit(1)
        print(f"Extracting internal subtitle from {args.mkv} (stream 0:s:{args.stream_idx})...")
        ref_path = extract_internal_srt(args.mkv, args.stream_idx)
        ref_tmp = ref_path
    else:
        if not os.path.exists(args.ref):
            print(f"Error: Reference subtitle file not found: {args.ref}", file=sys.stderr)
            sys.exit(1)
        ref_path = args.ref

    try:
        out_path = args.output or args.sub
        print(f"Parsing subtitles...")
        pt_entries = parse_srt(args.sub)
        ref_entries = parse_srt(ref_path)

        print(f"Aligning {len(pt_entries)} target cues to {len(ref_entries)} reference cues...")
        aligned, report = align_subtitles(pt_entries, ref_entries, enable_coarse_sync=not args.no_coarse_sync)

        if not args.dry_run:
            if out_path == args.sub and not args.no_backup:
                bak_path = f"{args.sub}.bak"
                if not os.path.exists(bak_path):
                    shutil.copy2(args.sub, bak_path)
                    print(f"Backup created at: {bak_path}")

            write_srt(aligned, out_path)
            print(f"Successfully saved synced subtitles to: {out_path}")
        else:
            print("[Dry-run mode] No files were modified.")

        if args.report:
            print("\n--- SYNCHRONIZATION REPORT ---")
            print(json.dumps(report, indent=2, ensure_ascii=False))

    finally:
        if ref_tmp and os.path.exists(ref_tmp):
            os.remove(ref_tmp)


if __name__ == "__main__":
    main()
