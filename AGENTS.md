# AGENTS.md — Manual de Arquitetura e Coordenação entre IAs

> **ATENÇÃO, AGENTE DE IA:** Este arquivo é a **Fonte Única da Verdade (Single Source of Truth)** deste projeto.
> O usuário está orquestrando a construção deste software em **5 Etapas**, podendo escolher diferentes modelos/IAs para executar cada etapa.
> **ANTES de escrever qualquer linha de código:**
> 1. Leia este arquivo (`AGENTS.md`) inteiramente.
> 2. Leia o arquivo `PROGRESSO_ETAPAS.md` para saber quais etapas já foram concluídas, quais arquivos já existem e o estado atual do banco de dados.
> 3. Execute **APENAS** a etapa que o usuário solicitou. Não antecipe etapas futuras sem permissão e não quebre contratos das etapas anteriores.
> 4. **TRANSPARÊNCIA EM TEMPO REAL (ARQUIVO POR ARQUIVO):** O usuário quer acompanhar a construção ao vivo. Sempre que for criar ou editar arquivos, trabalhe passo a passo (1 arquivo por vez ou anunciando claramente no chat e no `update_focus` o nome exato do arquivo que está editando naquele momento, ex.: *"Editando agora: `app/modules/ativos/service.py`"*), explicando em 1 frase simples o que está fazendo nele e fornecendo o link clicável do arquivo.
> 5. Ao concluir sua etapa, **atualize obrigatoriamente o `PROGRESSO_ETAPAS.md`** registrando arquivos criados/alterados, rotas adicionadas e instruções de handoff para a próxima IA.

---

## 1. Perfil do Usuário e Regras de Comunicação
- O usuário atua em **Suporte de TI (equipe de Telefonia e Internet)** e **NÃO é desenvolvedor experiente**.
- **Tom de comunicação:** Explique tudo em linguagem simples, clara e didática (como um Arquiteto de Software Sênior e Mentor).
- **Código:** Entregue sempre código **completo e funcional** (nunca deixe trechos como `# ... resto do código aqui` ou `TODO` que impeçam o sistema de rodar).
- **Ambiente:** Windows 10/11 com Python já instalado. Ao final de cada etapa, entregue instruções claras de como rodar e como testar no navegador.

---

## 2. Contexto do Negócio e Requisitos Inegociáveis
1. **Duas funções centrais:**
   - **Função 1 — Guia de Chamados (Checklist com Fases):** Ferramenta paralela ao sistema de chamados da empresa. O técnico escolhe um Modelo/Layout de chamado, informa o número do chamado externo, vincula **1 ou múltiplos ativos** (ex.: 1 Aparelho Celular + 1 Chip SIM + 1 Modem) e segue um passo a passo fase a fase (tarefas, dicas de como fazer, campos obrigatórios da fase, observações e regras automáticas).
   - **Função 2 — Controle de Ativos (+1.000 itens):** Cadastro, busca rápida (paginada no servidor), filtros, hierarquias livres (ex.: Unidade > Setor > Sala, ou Operadoras) e histórico completo de movimentações (Entrega, Devolução, Manutenção, Troca, Baixa) + anexos/fotos.
2. **REQUISITO CENTRAL — 100% Modular e Configurável pela Interface (Zero Hardcoding):**
   - **NADA pode ficar fixo no código.** Tipos de ativo (Celular, Chip SIM, Modem, Notebook...), seus campos (texto, número, data, seleção, sim/não), seus status, as hierarquias, os modelos/layouts de chamado, fases, tarefas e regras devem ser **dados armazenados no banco SQLite** e 100% editáveis pela interface web.
   - Dados iniciais de exemplo (foco em Telefonia e Internet) devem entrar apenas como *seed* inicial no banco caso o banco esteja vazio, podendo ser editados ou excluídos pelo usuário.
3. **Escala e Rede Local:**
   - Volume estimado: **Mais de 1.000 ativos**. Listagens de ativos e buscas **DEVEM ter paginação no servidor** (ex.: 25 ou 50 por página) e índices SQLite adequados.
   - Uso simultâneo: **1 a 4 colegas da equipe na mesma rede local** (PC e celular via Wi-Fi).
   - Ainda não há login/senha, mas deve haver um **seletor rápido de "Técnico / Responsável Atual"** no topo da tela (salvo em cookie/`localStorage` e configurável em `app_settings`) para registrar quem fez cada atendimento ou movimentação, preparando o caminho para autenticação futura.
4. **EXPERIÊNCIA DO USUÁRIO (UX) — EXTREMAMENTE INTUITIVA E UNIFICADA (Prioridade Máxima):**
   - **Zero Jargão de Programação na Interface:** Nunca exiba termos como `slug`, `chave JSON`, `status_key` ou `hierarchy_select` para o usuário final. Tudo deve estar em português simples do dia a dia de Suporte de TI.
   - **Design 100% Unificado:** Todas as telas (Painel, Chamados, Ativos, Layouts, Configurações e Backup/Rede) devem usar a mesma linguagem visual (`rounded-2xl`, sombras suaves, botões claros com hierarquia visual óbvia: ação principal em azul/verde vibrante, ações secundárias discretas).
   - **Fluxo Guiado "Sem Dúvida":** O técnico nunca pode ficar perdido na tela. Cada página deve deixar óbvio onde ele está, qual é o próximo clique principal e salvar ações de checklist de forma fluida.

---

## 3. Stack Tecnológica Oficial
- **Backend:** Python 3.10+ com **FastAPI**, **Uvicorn**, **Jinja2** e `python-multipart`.
- **Banco de Dados:** **SQLite 3** nativo (`sqlite3`), arquivo único localizado por padrão em `dados/sistema.db` (caminho configurável via `config.json` na raiz).
  - **Obrigatório em toda conexão SQLite:**
    ```sql
    PRAGMA journal_mode=WAL;
    PRAGMA synchronous=NORMAL;
    PRAGMA foreign_keys=ON;
    PRAGMA busy_timeout=5000;
    ```
- **Frontend:** **Jinja2 Templates + HTMX + Alpine.js + Tailwind CSS + SortableJS**.
  - **Sem Node.js, sem npm, sem build step.**
  - Os arquivos JS/CSS das bibliotecas (`htmx.min.js`, `alpine.min.js`, `Sortable.min.js`, `tailwindcss.js`) devem ser baixados/salvos localmente em `app/static/vendor/` (com fallback para CDN caso o arquivo local ainda não exista) para que o sistema funcione na rede local mesmo se a internet cair.
- **Exportação e Utilitários:** `openpyxl` (Excel), `csv` (nativo), `qrcode` + `pillow` (para etiquetas QR Code na Etapa 5).

---

## 4. Estrutura de Pastas e Módulos (Arquitetura Limpa)
Todas as IAs devem respeitar rigorosamente esta árvore de diretórios:

```text
d:\Antigravity\gerenciador-chamados\
├── AGENTS.md                     # Este manual de arquitetura para as IAs
├── PROGRESSO_ETAPAS.md           # Estado atual do projeto e handoff entre etapas
├── PROMPTS_PARA_OUTRA_IA.md      # Prompts prontos para o usuário acionar IAs
├── config.json                   # Caminho da pasta de dados (padrão: "./dados") e porta (8000)
├── requirements.txt              # Dependências Python enxutas
├── iniciar.bat                   # Script Windows que cria venv (se não existir), instala deps e sobe servidor
├── dados/                        # Pasta de dados locais (fácil backup copiando a pasta)
│   ├── sistema.db                # Banco SQLite único (modo WAL)
│   ├── anexos/                   # Fotos, termos PDF e arquivos anexados
│   └── backups/                  # Backups automáticos/manuais e exports JSON
└── app/
    ├── __init__.py
    ├── main.py                   # Ponto de entrada FastAPI, montagem de rotas e static
    ├── config_loader.py          # Leitura/gravação do config.json e caminhos de pastas
    ├── database.py               # Conexão SQLite WAL, criação de tabelas, índices e seed inicial
    ├── modules/
    │   ├── __init__.py
    │   ├── configuracao/         # Etapa 1: Tipos de ativo, campos dinâmicos, hierarquias, equipe
    │   │   ├── __init__.py
    │   │   ├── routes.py
    │   │   └── service.py
    │   ├── ativos/               # Etapa 2: CRUD dinâmico de ativos, busca paginada, movimentações, anexos
    │   │   ├── __init__.py
    │   │   ├── routes.py
    │   │   └── service.py
    │   ├── modelos_chamado/      # Etapa 3: Construtor visual de layouts de chamado, fases, tarefas e regras
    │   │   ├── __init__.py
    │   │   ├── routes.py
    │   │   └── service.py
    │   ├── chamados/             # Etapa 4: Execução do checklist, vínculo múltiplo de ativos, motor de regras
    │   │   ├── __init__.py
    │   │   ├── routes.py
    │   │   ├── service.py
    │   │   └── rules_engine.py   # Motor que valida travas (Regra C) e atualiza ativos (Regras A e B)
    │   └── armazenamento/        # Etapa 5: Export/Import JSON de layouts, Excel/CSV, Backup, QR Code e Rede
    │       ├── __init__.py
    │       ├── routes.py
    │       └── service.py
    ├── static/
    │   ├── css/
    │   │   └── custom.css
    │   ├── js/
    │   │   └── app.js            # Funções auxiliares (toast notifications, SortableJS helpers, técnico atual)
    │   └── vendor/               # Bibliotecas locais (htmx, alpine, sortable, tailwind)
    └── templates/
        ├── base.html             # Layout mestre responsivo (menu mobile + desktop, seletor de técnico, toasts)
        ├── dashboard.html        # Painel inicial (Home)
        ├── configuracao/         # Templates da Etapa 1
        ├── ativos/               # Templates da Etapa 2
        ├── modelos_chamado/      # Templates da Etapa 3
        ├── chamados/             # Templates da Etapa 4
        └── armazenamento/        # Templates da Etapa 5
```

---

## 5. Esquema Oficial do Banco de Dados (`app/database.py`)
O banco SQLite **deve** conter exatamente estas 9 tabelas desde a Etapa 1 (para que nenhuma etapa precise quebrar o esquema depois):

### 5.1. `app_settings`
```sql
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```
*Chaves padrão no seed:*
- `team_members`: `["Paulo", "Técnico 2", "Técnico 3"]` (editável na tela de configurações).
- `system_title`: `"Suporte TI — Telefonia & Internet"`.

### 5.2. `entity_types` (Tipos de Ativo Configuráveis)
```sql
CREATE TABLE IF NOT EXISTS entity_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    icon TEXT DEFAULT 'smartphone',
    description TEXT DEFAULT '',
    fields_schema TEXT NOT NULL,   -- JSON Array de objetos de campo
    statuses_schema TEXT NOT NULL, -- JSON Array de objetos de status
    sort_order INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```
*Formato de `fields_schema` (JSON):*
```json
[
  {
    "key": "imei_1",
    "label": "IMEI 1",
    "field_type": "text",
    "required": true,
    "show_in_table": true,
    "placeholder": "Digite os 15 dígitos do IMEI",
    "options": [],
    "sort_order": 1
  }
]
```
*(Tipos de campo suportados em `field_type`: `"text"`, `"number"`, `"date"`, `"select"`, `"boolean"`, `"textarea"`)*

*Formato de `statuses_schema` (JSON):*
```json
[
  {"key": "disponivel", "label": "Disponível em Estoque", "color": "emerald", "is_default": true},
  {"key": "em_uso", "label": "Em Uso", "color": "blue", "is_default": false},
  {"key": "manutencao", "label": "Em Manutenção", "color": "amber", "is_default": false},
  {"key": "baixado", "label": "Baixado / Inativo", "color": "rose", "is_default": false}
]
```

### 5.3. `hierarchy_nodes` (Hierarquias Livres em Árvore)
```sql
CREATE TABLE IF NOT EXISTS hierarchy_nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tree_name TEXT NOT NULL DEFAULT 'Localização / Setor',
    parent_id INTEGER NULL REFERENCES hierarchy_nodes(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    code TEXT DEFAULT '',
    sort_order INTEGER DEFAULT 0,
    metadata_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL
);
```

### 5.4. `assets` (Ativos Cadastrados — Suporte a +1.000 itens)
```sql
CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type_id INTEGER NOT NULL REFERENCES entity_types(id) ON DELETE RESTRICT,
    tag_code TEXT NOT NULL,        -- Identificador rápido (ex: Patrimônio, Número da Linha ou ICCID)
    display_name TEXT NOT NULL,    -- Nome/Modelo rápido para busca (ex: Samsung Galaxy A54 / Vivo 1199999-0000)
    status_key TEXT NOT NULL,      -- Chave do status conforme statuses_schema do tipo
    current_holder TEXT DEFAULT '',-- Usuário atual / Responsável pelo ativo
    hierarchy_id INTEGER NULL REFERENCES hierarchy_nodes(id) ON DELETE SET NULL,
    custom_data TEXT NOT NULL DEFAULT '{}', -- JSON com todos os valores dos campos dinâmicos
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_assets_type ON assets(type_id);
CREATE INDEX IF NOT EXISTS idx_assets_status ON assets(status_key);
CREATE INDEX IF NOT EXISTS idx_assets_tag ON assets(tag_code);
CREATE INDEX IF NOT EXISTS idx_assets_holder ON assets(current_holder);
CREATE INDEX IF NOT EXISTS idx_assets_hierarchy ON assets(hierarchy_id);
```

### 5.5. `asset_movements` (Histórico de Movimentações dos Ativos)
```sql
CREATE TABLE IF NOT EXISTS asset_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    movement_type TEXT NOT NULL,   -- Ex: 'Criacao', 'Entrega', 'Devolucao', 'Manutencao', 'Troca', 'Baixa', 'RegraAutomatica'
    from_status TEXT DEFAULT '',
    to_status TEXT DEFAULT '',
    from_holder TEXT DEFAULT '',
    to_holder TEXT DEFAULT '',
    from_hierarchy_id INTEGER NULL,
    to_hierarchy_id INTEGER NULL,
    ticket_id INTEGER NULL,        -- Preenchido se a movimentação foi disparada por um chamado
    technician TEXT NOT NULL,      -- Técnico da equipe que realizou a ação
    notes TEXT DEFAULT '',
    details_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_movements_asset ON asset_movements(asset_id, created_at DESC);
```

### 5.6. `ticket_templates` (Layouts / Modelos de Chamado Configuráveis)
```sql
CREATE TABLE IF NOT EXISTS ticket_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    category TEXT DEFAULT 'Telefonia & Internet',
    description TEXT DEFAULT '',
    icon TEXT DEFAULT 'clipboard-list',
    structure_json TEXT NOT NULL,  -- JSON completo com fases, tarefas, dicas, campos da fase e regras A/B/C
    is_active INTEGER DEFAULT 1,
    sort_order INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```
*Formato de `structure_json` (Contrato entre Etapa 3 e Etapa 4):*
```json
{
  "expected_asset_roles": ["Aparelho", "Chip SIM", "Modem"],
  "phases": [
    {
      "id": "phase_1",
      "title": "1. Triagem e Preparação do Kit",
      "description": "Separar aparelho e chip no estoque e validar dados da linha.",
      "help_text": "Dica: Verifique no portal da operadora se o ICCID está ativo antes de inserir no aparelho.",
      "tasks": [
        {
          "id": "task_1",
          "label": "Conferir IMEI do aparelho e ICCID do chip",
          "required": true,
          "tip": "Digite *#06# no celular para ver o IMEI na tela."
        }
      ],
      "fields": [
        {
          "key": "usuario_destino",
          "label": "Nome do Usuário Recebedor",
          "field_type": "text",
          "required": true
        },
        {
          "key": "setor_destino_id",
          "label": "Setor / Localização de Destino",
          "field_type": "hierarchy_select",
          "required": false
        }
      ],
      "rules": [
        {
          "id": "rule_1",
          "trigger": "on_phase_complete",
          "target_asset_role": "ALL",
          "action_type": "update_asset",
          "set_status": "em_uso",
          "set_holder_from_field": "usuario_destino",
          "set_hierarchy_from_field": "setor_destino_id",
          "movement_type": "Entrega",
          "movement_note": "Entregue automaticamente ao concluir fase do chamado"
        }
      ]
    }
  ]
}
```

### 5.7. `tickets` (Instâncias de Chamados em Atendimento / Histórico)
```sql
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    external_ref TEXT NOT NULL,    -- Número do chamado no outro sistema da empresa
    template_id INTEGER NULL REFERENCES ticket_templates(id) ON DELETE SET NULL,
    template_name_snapshot TEXT NOT NULL,
    title TEXT NOT NULL,
    requester_name TEXT DEFAULT '',
    hierarchy_id INTEGER NULL REFERENCES hierarchy_nodes(id) ON DELETE SET NULL,
    technician TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'em_andamento', -- 'em_andamento', 'pausado', 'concluido', 'cancelado'
    current_phase_index INTEGER DEFAULT 0,
    state_json TEXT NOT NULL,      -- Cópia viva das fases com tarefas marcadas, valores de campos, logs de regras
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT NULL
);
CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status);
CREATE INDEX IF NOT EXISTS idx_tickets_extref ON tickets(external_ref);
```

### 5.8. `ticket_assets` (Vínculo Múltiplo entre Chamado e Ativos)
```sql
CREATE TABLE IF NOT EXISTS ticket_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    asset_role TEXT DEFAULT 'Principal', -- Ex: 'Aparelho Entregue', 'Chip SIM', 'Modem', 'Aparelho Recolhido'
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(ticket_id, asset_id)
);
```

### 5.9. `attachments` (Anexos e Fotos Locais)
```sql
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_type TEXT NOT NULL,      -- 'asset' ou 'ticket'
    owner_id INTEGER NOT NULL,
    original_filename TEXT NOT NULL,
    stored_filename TEXT NOT NULL,
    mime_type TEXT DEFAULT '',
    file_size INTEGER DEFAULT 0,
    description TEXT DEFAULT '',
    uploaded_by TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attachments_owner ON attachments(owner_type, owner_id);
```

---

## 6. Divisão Oficial das 5 Etapas

| Etapa | Escopo Exato | Módulos Principalmente Afetados |
| :--- | :--- | :--- |
| **Etapa 1** | Fundação do projeto, `iniciar.bat`, banco SQLite WAL com as 9 tabelas + seed inicial editável de Telefonia/Internet, layout base responsivo, seletor de técnico da equipe, e **Motor de Tipos de Ativo, Campos Dinâmicos e Hierarquias** (com arrastar-e-soltar SortableJS). | `app/main.py`, `app/database.py`, `app/modules/configuracao/`, `app/templates/configuracao/` |
| **Etapa 2** | **Controle de Ativos (+1.000 itens)**: CRUD com formulário 100% gerado pelos campos da Etapa 1, busca rápida e filtros paginados no servidor, registro de movimentações (Entrega, Devolução, Manutenção, Troca, Baixa), linha do tempo de histórico e upload/visualização de **Anexos/Fotos**. | `app/modules/ativos/`, `app/templates/ativos/` |
| **Etapa 3** | **Construtor Visual de Modelos (Layouts) de Chamado**: Criar/editar/duplicar/excluir layouts, adicionar fases e tarefas, reordenar fases e tarefas com arrastar-e-soltar (mouse e toque mobile), textos de ajuda/dicas, campos obrigatórios da fase e configurador visual de **Regras Automáticas (A, B e C)**. | `app/modules/modelos_chamado/`, `app/templates/modelos_chamado/` |
| **Etapa 4** | **Execução de Chamados (Guia Passo a Passo)**: Iniciar atendimento a partir de um layout, vincular múltiplos ativos (ex.: Celular + Chip + Modem), marcar tarefas do checklist em tempo real, validar travas de fase (Regra C), disparar atualizações automáticas nos ativos e histórico (Regras A e B), linha do tempo e anexos no chamado. | `app/modules/chamados/`, `app/templates/chamados/`, `app/templates/dashboard.html` |
| **Etapa 5** | **Layouts JSON, Exportação Excel/CSV, Backup, QR Code e Guia de Rede**: Exportar/importar layouts em `.json`, exportar ativos/chamados/movimentações em `.xlsx` e `.csv`, botão de backup instantâneo, gerador de etiquetas QR Code para impressão e guia passo a passo na tela para Firewall do Windows, IP fixo, NSSM e Tailscale. | `app/modules/armazenamento/`, `app/templates/armazenamento/` |
