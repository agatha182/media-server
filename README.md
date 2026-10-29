# Servidor de Mídia Pessoal (Jellyfin)

Este repositório contém a infraestrutura e as ferramentas de suporte do meu servidor pessoal de mídia, baseado no ecossistema **Jellyfin** e gerenciado via **Docker Compose**.

O objetivo do ambiente é automatizar todo o ciclo de vida do catálogo: busca, download, categorização, obtenção de metadados e legendas, além de prover streaming de filmes e séries com aceleração e alta compatibilidade.

---

## 🚀 Arquitetura & Serviços

Todos os serviços rodam em contêineres Docker interligados no arquivo [`docker-compose.yml`](file:///home/agatha/Projetos/media-server/docker-compose.yml):

| Serviço | Porta WebUI / Acesso | Descrição |
|---|---|---|
| **[Jellyfin](https://jellyfin.org/)** | `:8096` | Servidor central de streaming e gerenciamento da biblioteca de mídia. |
| **[qBittorrent](https://www.qbittorrent.org/)** | `:8081` | Cliente BitTorrent para downloads automatizados. |
| **[Sonarr](https://sonarr.tv/)** | `:8989` | Gerenciador e organizador automático de séries de TV. |
| **[Radarr](https://radarr.video/)** | `:7878` | Gerenciador e organizador automático de filmes. |
| **[Prowlarr](https://prowlarr.com/)** | `:9696` | Indexador unificado integrado ao Sonarr, Radarr e qBittorrent. |
| **[Bazarr](https://www.bazarr.media/)** | `:6767` | Download e gerenciamento automático de legendas. |
| **[FlareSolverr](https://github.com/FlareSolverr/FlareSolverr)** | `:8191` | Proxy para resolução de desafios Cloudflare em indexadores. |

### Comandos de Operação

```bash
# Iniciar todos os serviços em segundo plano
docker compose up -d

# Visualizar status dos contêineres
docker compose ps

# Verificar logs em tempo real (exemplo com Jellyfin)
docker compose logs -f jellyfin

# Parar os serviços
docker compose down
```

---

## 📁 Estrutura de Diretórios

```
media-server/
├── docker-compose.yml          # Definição e orquestração dos serviços
├── sync_subtitles.py           # Utilitário de sincronização de legendas PT-BR
├── tests/                      # Suíte de testes automatizados do sincronizador
│   └── test_sync_subtitles.py
├── config/                     # Volumes persistentes de configuração dos serviços
│   ├── jellyfin/
│   ├── sonarr/
│   ├── radarr/
│   ├── prowlarr/
│   ├── bazarr/
│   └── qbittorrent/
└── media/                      # Armazenamento compartilhado de conteúdo
    ├── filmes/                 # Biblioteca de filmes (gerenciada pelo Radarr)
    ├── series/                 # Biblioteca de séries (gerenciada pelo Sonarr)
    └── torrents/               # Área de download e seeding (qBittorrent)
```

---

## 🎬 Sincronização de Legendas (`sync_subtitles.py`)

No dia a dia do servidor, foi desenvolvido o script [`sync_subtitles.py`](file:///home/agatha/Projetos/media-server/sync_subtitles.py), projetado para resolver um problema recorrente no consumo de séries e filmes legendados.

### Por que o script foi criado?

1. **Problema das legendas externas em PT-BR**:
   - Legendas baixadas automaticamente pelo Bazarr ou sites de terceiros frequentemente vêm de releases ligeiramente diferentes (diferença de taxa de quadros como 23.976 fps vs. 25 fps PAL, cortes de intervalos comerciais em transmissões HDTV vs. WEB-DL, ou offsets globais).
   - Além disso, legendas traduzidas por fãs muitas vezes mesclam duas falas curtas em uma única linha ou dividem falas longas. Em abordagens ingênuas de sincronização, isso gerava falas que sumiam prematuramente ou ficavam espremidas na tela por frações de segundo.

2. **A referência ideal já está no vídeo**:
   - Os arquivos de vídeo baixados (`.mkv`) quase sempre trazem embutida uma faixa oficial de legendas em inglês (Closed Captions / SDH) com **minutagem 100% perfeita**, exatamente alinhada à fala dos atores no áudio.

3. **A solução adotada**:
   - Em vez de reajustar manualmente ou sofrer com descompasso, o script extrai a faixa de referência em inglês do próprio arquivo `.mkv` (via `ffmpeg`) e usa **Programação Dinâmica (DP) monótona** para transferir a minutagem perfeita para a legenda externa em português, preservando o texto e a tradução humana intactos.
   - **Preservação de cenas em outros idiomas**: Cenas onde os personagens falam outros idiomas (como espanhol) e a legenda em inglês apenas indicava `[in Spanish]`, mas a legenda em PT-BR trazia a tradução real, são identificadas e mantidas com seu tempo de fala original.
   - **Proteção de textos em tela e créditos**: Avisos de tempo (`30 HORAS ANTES`, `TRÊS DIAS ANTES`), placas e créditos de tradução não são forçados em cima de diálogos alheios.

### Por que criamos testes automatizados (`tests/test_sync_subtitles.py`)?

Como grande parte das operações e manutenção deste servidor é delegada e executada diretamente por **Agentes de IA**, ter um mecanismo com salvaguardas era essencial:

- **Segurança para execução autônoma**: Um agente de IA pode chamar o sincronizador para corrigir temporadas inteiras de forma autônoma. Os testes garantem que o algoritmo nunca comprima falas para menos de 800ms, nunca introduza sobreposições e nunca trunque linhas mescladas.
- **Cobertura sintética e regressão real**:
  - Testes unitários sintéticos validam cenários matemáticos de detecção de offset global, drift linear de framerate, mesclagens (`1:N`) e divisões (`N:1`).
  - Testes de regressão usam episódios reais arquivados para comprovar taxa zero de falas espremidas e alinhamento de bordas acima de 90%.

### Como usar o sincronizador

#### 1. Sincronização direta a partir do MKV (Recomendado)
Extrai automaticamente a faixa interna de referência em inglês, cria um backup `.bak` de segurança e sincroniza a legenda externa:
```bash
./sync_subtitles.py --mkv "media/series/9-1-1/Season 9/9-1-1.S09E16.1080p.x265-ELiTE.mkv" \
                    --sub "media/series/9-1-1/Season 9/9-1-1.S09E16.1080p.x265-ELiTE.pt-BR.srt"
```

#### 2. Modo Simulação com Relatório Estruturado (`--dry-run` e `--report`)
Inspeciona os cálculos de offset, drift e movimentos sem modificar arquivos (ideal para análise prévia por agentes):
```bash
./sync_subtitles.py --mkv "video.mkv" \
                    --sub "legenda.pt-BR.srt" \
                    --dry-run --report
```

Exemplo de saída do relatório:
```json
{
  "coarse_offset_ms": 3758.15,
  "coarse_drift_slope": 0.99995,
  "total_target_cues": 726,
  "total_reference_cues": 1001,
  "aligned_cues": 726,
  "move_counts": {
    "1:1": 340,
    "1:N": 238,
    "N:1": 47,
    "1:0": 47,
    "0:1": 38
  },
  "exact_reference_boundary_matches": 333
}
```

#### 3. Execução da Suíte de Testes
```bash
python3 -m unittest tests/test_sync_subtitles.py -v
```
