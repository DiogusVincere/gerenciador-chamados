# PROGRESSO_ETAPAS.md — Diário de Bordo e Passagem de Bastão entre IAs

> **INSTRUÇÃO PARA A IA ATUAL:** Sempre atualize este arquivo ao terminar sua etapa. Marque o status como `CONCLUÍDA`, liste todos os arquivos criados ou modificados, descreva os endpoints/funções disponíveis para as próximas etapas e anote qualquer observação técnica importante.

---

## Status Geral das Etapas

- [x] **Etapa 0:** Planejamento de Arquitetura e Kit de Coordenação entre IAs (`AGENTS.md`, `PROGRESSO_ETAPAS.md`, `PROMPTS_PARA_OUTRA_IA.md`) — **CONCLUÍDA**
- [x] **Etapa 1:** Fundação do Projeto, Banco SQLite WAL + Motor de Tipos de Ativo, Campos Dinâmicos e Hierarquias — **CONCLUÍDA**
- [x] **Etapa 2:** Controle de Ativos (+1.000 itens), Busca Paginada, Movimentações e Anexos/Fotos — **CONCLUÍDA**
- [x] **Etapa 3:** Construtor Visual de Modelos (Layouts) de Chamado e Motor de Regras (A, B e C) — **CONCLUÍDA**
- [x] **Etapa 4:** Execução de Chamados (Guia Passo a Passo, Vínculo Múltiplo de Ativos e Disparo de Regras) — **CONCLUÍDA**
- [x] **Etapa 5:** Exportação/Importação JSON, Excel/CSV, Backup, Etiquetas QR Code e Guia de Rede (Firewall/Tailscale/NSSM) — **CONCLUÍDA**

---

## Registro Detalhado por Etapa

### Etapa 0 — Planejamento e Coordenação
- **Status:** CONCLUÍDA
- **Responsável:** Arquiteto Principal (Gemini)
- **Arquivos criados:** `AGENTS.md`, `PROGRESSO_ETAPAS.md`, `PROMPTS_PARA_OUTRA_IA.md`.

---

### Etapa 1 — Fundação + Motor de Tipos, Campos e Hierarquias
- **Status:** CONCLUÍDA
- **Responsável:** Arquiteto Principal (Gemini)
- **Arquivos criados/modificados:**
  - `config.json`: Configuração da pasta de dados (`./dados`), host (`0.0.0.0`) e porta (`8000`).
  - `requirements.txt`: Dependências (`fastapi`, `uvicorn`, `jinja2`, `python-multipart`, `openpyxl`, `qrcode`, `pillow`).
  - `iniciar.bat`: Script Windows 10/11 que cria a `.venv`, instala dependências, mostra o IP local da rede Wi-Fi/LAN e sobe o servidor FastAPI na porta 8000.
  - `app/config_loader.py`: Funções `load_config()`, `save_config()`, `get_data_dir()` e `ensure_data_directories()` (garante `dados/`, `dados/anexos/` e `dados/backups/`).
  - `app/database.py`: Conexão SQLite com `PRAGMA journal_mode=WAL;`, `foreign_keys=ON;`, `busy_timeout=5000;`, context manager `db_session()`, criação das **9 tabelas oficiais** (`app_settings`, `entity_types`, `hierarchy_nodes`, `assets`, `asset_movements`, `ticket_templates`, `tickets`, `ticket_assets`, `attachments`) e seed inicial editável focado em Telefonia e Internet (*Celular Corporativo*, *Chip SIM / Linha Móvel*, *Modem / Roteador 4G/5G*, árvores de hierarquia e 3 modelos de chamado iniciais).
  - `app/main.py`: Aplicação FastAPI com `lifespan` que inicializa o banco e monta `/static` e o router de `/configuracao`, além da rota `/` (`dashboard.html`).
  - `app/modules/configuracao/service.py`: CRUD completo de `entity_types`, campos dinâmicos (`fields_schema`), status dinâmicos (`statuses_schema`), árvores de hierarquia (`hierarchy_nodes`), configurações gerais (`app_settings`) e resumo do dashboard.
  - `app/modules/configuracao/routes.py`: Rotas web e endpoints JSON para o SortableJS (`/configuracao`, `/configuracao/tecnico-atual`, `/configuracao/tipos/*`, `/configuracao/hierarquias/*`, `/configuracao/geral/salvar`).
  - `app/static/css/custom.css` e `app/static/js/app.js`: Suporte visual e inicializador automático `initSortableLists()` do SortableJS com suporte a mouse e toque mobile (`data-sortable-url`, `data-sortable-mode="ids|keys"`).
  - `app/static/vendor/`: Bibliotecas front-end locais (`tailwindcss.js`, `htmx.min.js`, `Sortable.min.js`, `alpine.min.js`) com fallback CDN no `base.html`.
  - `app/templates/base.html`, `app/templates/dashboard.html`, `app/templates/configuracao/index.html`: Interface responsiva completa.
- **Notas de Handoff IMPORTANTES para a IA da Etapa 2 (`app/modules/ativos/`):**
  1. **Como obter o banco de dados:** Use `from app.database import db_session, now_iso`.
  2. **Como obter tipos de ativo, campos e hierarquias prontos:** Você pode importar direto de `from app.modules.configuracao import service as config_service`:
     - `config_service.list_entity_types()` retorna todos os tipos com `fields` (lista ordenada de dicionários do `fields_schema`) e `statuses` (lista de dicionários do `statuses_schema`).
     - `config_service.get_entity_type(type_id)` retorna um tipo específico com seus `fields` e `statuses` já desserializados.
     - `config_service.list_hierarchy_trees()` retorna um dicionário `{tree_name: [nodes...]}` onde cada nó já tem `full_path` (ex: `"Matriz / Sede Principal > TI — Telefonia & Redes (Estoque)"`) e `depth`.
     - `config_service.get_all_settings()` retorna `system_title`, `team_members` e `items_per_page`.
  3. **Como saber qual é o técnico logado/selecionado no topo:** Leia o cookie `request.cookies.get("current_technician")` (com fallback para `settings["team_members"][0]`). Passe `settings`, `current_technician` e `active_nav="ativos"` para o contexto de todos os templates que estendem `base.html`.
  4. **Como armazenar anexos na Etapa 2:** Use `ensure_data_directories()["anexos_dir"]` de `app.config_loader` para salvar os arquivos físicos e grave os metadados na tabela `attachments` (`owner_type='asset'`, `owner_id=asset_id`).
  5. **Registro no `app/main.py`:** Ao criar `app/modules/ativos/routes.py` com `router = APIRouter(prefix="/ativos", tags=["Ativos"])`, basta incluir `app.include_router(ativos_router)` em `app/main.py`.

---

### Etapa 2 — Controle de Ativos, Movimentações e Anexos
- **Status:** CONCLUÍDA
- **Responsável:** GitHub Copilot
- **Arquivos criados/modificados:**
  - `app/modules/ativos/service.py`: CRUD dinâmico de ativos, busca paginada no servidor, montagem de dados personalizados, movimentações, histórico e anexos.
  - `app/modules/ativos/routes.py`: Rotas web para listagem, criação, edição, detalhe, exclusão, movimentações e upload/download/exclusão de anexos.
  - `app/templates/ativos/index.html`: Busca rápida, filtros por tipo/status/localização e paginação server-side.
  - `app/templates/ativos/form.html`: Formulário dinâmico baseado em `fields_schema` e `statuses_schema`.
  - `app/templates/ativos/detail.html`: Dados do ativo, movimentações, anexos e ações operacionais.
  - `app/main.py`: Inclusão do router `ativos_router` com prefixo `/ativos`.
- **Rotas e Serviços entregues:**
  - `GET /ativos`: Lista paginada com filtros `q`, `type_id`, `status`, `hierarchy_id` e `page`.
  - `GET /ativos/novo`, `POST /ativos/novo`: Cadastro de ativo com campos personalizados.
  - `GET /ativos/{id}`, `GET /ativos/{id}/editar`, `POST /ativos/{id}/editar`: Visualização e edição.
  - `POST /ativos/{id}/excluir`: Exclusão do ativo e dados dependentes.
  - `POST /ativos/{id}/movimentar`: Entrega, devolução, manutenção, troca ou baixa, alterando status, responsável e localização e gravando em `asset_movements`.
  - `POST /ativos/{id}/anexos`: Upload JPG/PNG/WEBP/PDF até 15 MB em `dados/anexos` com metadados em `attachments`.
  - `GET /ativos/{id}/anexos/{attachment_id}/ver`: Visualização/download do arquivo.
  - `POST /ativos/{id}/anexos/{attachment_id}/excluir`: Exclusão do arquivo físico e do metadado.
- **Como foi testado:** Validação sintática Pylance; `compileall app`; inicialização Uvicorn; `GET /ativos` e `GET /ativos/novo` com status 200; cadastro, detalhe e movimentação por HTTP com status 303/200; limpeza confirmou `COUNT(*)` igual a 0 em `assets`.
- **Notas para a IA da Etapa 3:**
  - Use `assets` e `ticket_assets` somente a partir da Etapa 4; nesta etapa não foram alterados os contratos das etapas seguintes.
  - Para obter tipos configurados use `config_service.list_entity_types()` e `config_service.get_entity_type(type_id)`.
  - Para obter todos os nós de localização use `config_service.list_hierarchy_trees()`.
  - Use `request.cookies.get("current_technician")` com fallback às equipes configuradas ao registrar ações futuras.
  - Os ativos já oferecem dados dinâmicos em `custom_data`, status via `statuses_schema`, histórico em `asset_movements` e arquivos em `attachments`.

---

### Etapa 3 — Construtor Visual de Modelos (Layouts) de Chamado e Regras
- **Status:** CONCLUÍDA
- **Responsável:** Arquiteto Principal (Gemini)
- **Arquivos criados/modificados:**
  - `app/modules/modelos_chamado/service.py`: CRUD completo de layouts (`ticket_templates`), duplicação em 1 clique, reordenação, gestão de fases (`save_phase`, `delete_phase`, `reorder_phases`), tarefas do checklist (`save_task_in_phase`, `delete_task_from_phase`, `reorder_tasks_in_phase`), campos obrigatórios da fase (`save_field_in_phase`, `delete_field_from_phase`, `reorder_fields_in_phase`) e configurador de regras automáticas A e B (`save_rule_in_phase`, `delete_rule_from_phase`).
  - `app/modules/modelos_chamado/routes.py`: Rotas sob `/modelos` para listagem, criação, duplicação, exclusão, reordenação via SortableJS e o construtor visual completo `/modelos/{template_id}`.
  - `app/templates/modelos_chamado/index.html`: Tela de listagem de layouts com resumo de fases, tarefas, regras, papéis de ativos esperados e trilha rápida de fases.
  - `app/templates/modelos_chamado/editor.html`: Construtor visual em duas colunas com arrastar-e-soltar (SortableJS para fases, tarefas e campos), caixas de dicas/como fazer e configurador visual de Regras Automáticas (A, B e C).
  - `app/main.py`: Registro do `modelos_router` junto ao `configuracao_router` e `ativos_router`.
- **Como foi testado:** Teste ASGI automatizado validando `GET /modelos -> 200 OK`, `GET /modelos/1 -> 200 OK` e integração simultânea com `GET /ativos -> 200 OK`.
- **Notas de Handoff IMPORTANTES para a IA da Etapa 4 (`app/modules/chamados/`):**
  1. **Como obter os layouts de chamado prontos:** Importe `from app.modules.modelos_chamado import service as modelos_service`:
     - `modelos_service.list_ticket_templates()` retorna os layouts com `d["structure"]` já normalizado (`expected_asset_roles` e `phases`).
     - `modelos_service.get_ticket_template(template_id)` retorna um layout específico pronto para gerar a cópia viva `state_json` na tabela `tickets`.
  2. **Estrutura de `rules` dentro de cada fase (`structure["phases"][i]["rules"]`):**
     - `trigger`: `"on_phase_complete"`
     - `target_asset_role`: `"ALL"` ou o nome de um papel específico em `ticket_assets.asset_role` (ex: `"Aparelho Celular"`, `"Chip SIM"`).
     - `set_status`: chave do novo status para atualizar em `assets.status_key` (vazio se não alterar).
     - `set_holder_from_field`: chave do campo da fase cujo valor preenchido deve ser copiado para `assets.current_holder` (ou `"__CLEAR__"` para esvaziar o usuário atual).
     - `set_hierarchy_from_field`: chave do campo da fase cujo ID deve ser copiado para `assets.hierarchy_id`.
     - `copy_from_phase_field` e `copy_field_to_custom_key`: se preenchidos, copiam o valor do campo da fase para dentro do JSON `assets.custom_data[copy_field_to_custom_key]`.
     - `movement_type` e `movement_note`: tipo e observação para gravar automaticamente em `asset_movements` com o `ticket_id` do chamado!
  3. **Trava de Fase (Regra C):** Antes de permitir concluir uma fase na Etapa 4, verifique se todas as `tasks` daquela fase com `"required": true` estão marcadas como concluídas e se todos os `fields` daquela fase com `"required": true` estão preenchidos.

---

### Etapa 4 — Execução de Chamados (Guia Passo a Passo + Vínculo com Ativos)
- **Status:** CONCLUÍDA
- **Responsável:** Arquiteto Principal (Gemini)
- **Arquivos criados/modificados:**
  - `app/modules/chamados/rules_engine.py`: Motor de regras completo implementando a **Regra C** (`validate_phase_completion` — trava conclusão da fase se houver tarefa obrigatória desmarcada ou campo obrigatório em branco) e as **Regras A e B** (`execute_phase_rules` — atualiza status, usuário atual, hierarquia/localização e campos personalizados dos ativos vinculados com papel `ALL` ou papel específico, gravando automaticamente em `asset_movements` com o `ticket_id`).
  - `app/modules/chamados/service.py`: Criação de chamados com cópia viva (`state_json`) do layout, vínculo e desvínculo de múltiplos ativos (`ticket_assets`), progresso de fases e tarefas, conclusão de fase com disparo do motor de regras, linha do tempo e anexos (`owner_type='ticket'`).
  - `app/modules/chamados/routes.py`: Rotas web sob `/chamados` (`GET /chamados`, `GET/POST /chamados/novo`, `GET /chamados/{id}`, vínculo/desvínculo de ativos, processamento de fases e upload/download/exclusão de anexos).
  - `app/templates/chamados/index.html`, `app/templates/chamados/new.html` e `app/templates/chamados/detail.html`: Interface responsiva do guia passo a passo de atendimento.
  - `app/templates/dashboard.html` e `app/main.py`: Inclusão do `chamados_router` e atualização do Painel Inicial com atalhos e lista de atendimentos recentes.
- **Como foi testado:** Teste E2E automatizado criando 2 ativos (Celular + Chip SIM), abrindo chamado com vínculo múltiplo, testando bloqueio da Regra C em fase incompleta, concluindo as 3 fases e verificando que ambos os ativos mudaram automaticamente para `em_uso`, atualizaram o `current_holder` e receberam registro em `asset_movements` com o `ticket_id`.
- **Notas de Handoff IMPORTANTES para a IA da Etapa 5 (`app/modules/armazenamento/`):**
  1. **Registro no `app/main.py`:** Crie `app/modules/armazenamento/routes.py` com `router = APIRouter(prefix="/armazenamento", tags=["Armazenamento & Rede"])` e registre `app.include_router(armazenamento_router)` em `app/main.py` (o menu superior do `base.html` já aponta para `/armazenamento` com `active_nav = "armazenamento"`).
  2. **O que entregar na Etapa 5:**
     - **Exportar e Importar Layouts em `.json`:** Permitir baixar um arquivo `.json` com os `ticket_templates` e `entity_types` (ou um layout individual) e importar um `.json` enviado pelo usuário (criando ou atualizando os layouts/tipos pelo `slug`).
     - **Exportar para Excel (`.xlsx` via `openpyxl`) e `.csv`:** Exportar Ativos (expandindo as chaves do JSON `custom_data` em colunas da planilha!), Histórico de Movimentações (`asset_movements`) e Histórico de Chamados (`tickets`).
     - **Backup Instantâneo Local:** Botão que usa a API nativa `sqlite3.Connection.backup()` para criar uma cópia segura `sistema_backup_YYYYMMDD_HHMMSS.db` dentro de `ensure_data_directories()["backups_dir"]`, listando os backups existentes com botão para download.
     - **Gerador de Etiquetas QR Code para Impressão:**Usar a biblioteca `qrcode` (já instalada na `.venv`) para gerar uma página limpa de impressão com QR Code, `tag_code` e `display_name` dos ativos selecionados/filtrados.
     - **Guia Passo a Passo de Rede Local e Acesso Externo:** Detectar o IP local da máquina (`socket`) mostrando o link `http://SEU_IP:8000` (e um QR Code na tela para abrir no celular via Wi-Fi!), além do tutorial didático na tela para: (a) Liberar porta 8000 no Firewall do Windows (com comando `netsh advfirewall` pronto para copiar), (b) IP Fixo no Windows, (c) Iniciar junto com o Windows via NSSM, e (d) Acesso externo via Tailscale.

---

### Etapa 5 — Export/Import JSON, Excel/CSV, Backup, QR Code e Rede
- **Status:** CONCLUÍDA
- **Responsável:** GitHub Copilot
- **Arquivos criados/modificados:**
  - `app/modules/armazenamento/service.py`: Exportação/importação JSON de tipos e layouts, exportação XLSX e CSV, backup SQLite nativo, listagem/download de backups, detecção do IP local e geração de QR Codes.
  - `app/modules/armazenamento/routes.py`: Rotas em `/armazenamento` para JSON, XLSX, CSV, backups, QR da rede e etiquetas de ativos.
  - `app/templates/armazenamento/index.html`: Painel unificado de layouts, planilhas, backups, rede local e tutorial Windows/NSSM/Tailscale.
  - `app/templates/armazenamento/qr.html`: Folha responsiva de etiquetas QR pronta para impressão.
  - `app/main.py`: Inclusão do `armazenamento_router`.
- **Rotas e Serviços entregues:**
  - `GET /armazenamento`: Painel completo da Etapa 5.
  - `GET /armazenamento/layouts/exportar`: Exporta tipos e layouts em `.json`.
  - `POST /armazenamento/layouts/importar`: Importa ou atualiza tipos/layouts pelo `slug`.
  - `GET /armazenamento/exportar/ativos.xlsx`, `movimentacoes.xlsx`, `chamados.xlsx`: Planilhas Excel.
  - `GET /armazenamento/exportar/{assets|asset_movements|tickets}.csv`: Exportações CSV.
  - `POST /armazenamento/backup/criar`: Cria backup seguro pelo `sqlite3.Connection.backup()`.
  - `GET /armazenamento/backup/{filename}/download`: Baixa um backup existente.
  - `GET /armazenamento/rede/qr`: QR Code do endereço local de acesso.
  - `POST /armazenamento/qr/gerar`: Gera folha de etiquetas QR pelos IDs dos ativos.
- **Como foi testado:** Compilação `compileall app`; validação sintática Pylance dos módulos novos; `GET /armazenamento` com HTTP 200; exportação JSON obtida com sucesso; exportação XLSX obtida com sucesso; exportação CSV obtida com sucesso; QR de rede gerado como PNG; criação de backup SQLite real em `dados/backups`; teste de importação do próprio JSON exportado.
- **Estado final:** Todas as 5 etapas estão concluídas. A aplicação está pronta para uso local em rede, com importação/exportação, backups, planilhas e etiquetas.

---

### Ajuste visual pós-etapas — Cabeçalho e painel inicial
- **Status:** CONCLUÍDO
- **Responsável:** GitHub Copilot
- **Arquivos alterados:** `app/templates/base.html`, `app/templates/dashboard.html`, `app/static/css/custom.css`, `PROGRESSO_ETAPAS.md`.
- **Correções:** O cabeçalho passou a compactar melhor a marca, o técnico e o menu em telas menores. A navegação completa é aberta pelo menu móvel até telas muito largas, evitando conteúdo cortado ou sobreposição. O bloco central do painel ganhou cantos arredondados e ações empilhadas corretamente no celular.
- **Validação:** `compileall app` concluído sem erros; `GET /` e `GET /ativos` responderam com HTTP 200.

### Ajuste de cabeçalho responsivo
- **Status:** CONCLUÍDO
- **Responsável:** GitHub Copilot
- **Arquivos alterados:** `app/templates/base.html`, `app/static/css/custom.css`, `PROGRESSO_ETAPAS.md`.
- **Correção:** Removida a dependência das classes de quebra usadas anteriormente no cabeçalho. O menu completo só aparece em telas largas; telas menores mostram corretamente a marca, o técnico atual e o botão de menu sem sobreposição.
- **Validação:** `compileall app` concluído sem erros; `GET /` respondeu com HTTP 200 e a página incluiu os elementos corrigidos do cabeçalho.

### Simplificação do cabeçalho
- **Status:** CONCLUÍDO
- **Responsável:** GitHub Copilot
- **Arquivos alterados:** `app/templates/base.html`, `app/static/css/custom.css`, `PROGRESSO_ETAPAS.md`.
- **Correção:** O cabeçalho foi reduzido para quatro responsabilidades: marca, Início, Chamados, Ativos e técnico atual. Links administrativos foram removidos da linha principal e permanecem acessíveis no menu. Em telas menores, o slogan é ocultado e o cabeçalho fica somente com marca, técnico e botão de menu.
- **Validação:** `compileall app` concluído sem erros; `GET /` respondeu com HTTP 200.

### Ajuste do seletor de técnico
- **Status:** CONCLUÍDO
- **Arquivos alterados:** `app/static/css/custom.css`, `PROGRESSO_ETAPAS.md`.
- **Correção:** O seletor de técnico não herda mais o fundo branco e a altura grande dos campos de formulário. Agora fica alinhado ao cabeçalho com fundo transparente e altura compacta.
- **Validação:** Confirmado no navegador: fundo transparente, altura de 28px para o seletor e controle total de 40px.


### Ajuste visual do cadastro de ativos

- Arquivo alterado: `app/templates/ativos/form.html`.
- Os campos de identificação e os campos personalizados ganharam borda visível e espaçamento interno.
- Validação: `GET /ativos/novo` retornou HTTP 200 e o HTML incluiu as classes corrigidas. Rotas adicionadas: nenhuma.
- Para conferir a alteração, abra Ativos > Novo ativo e confira os campos ao trocar o tipo de ativo. A edição usa o mesmo formulário.

### Entrada de ativos em estoque e cadastro em lote

- Arquivos alterados: `app/modules/ativos/service.py`, `app/modules/ativos/routes.py`, `app/templates/ativos/form.html` e `PROGRESSO_ETAPAS.md`.
- O cadastro usa o status inicial configurado para cada tipo e deixa o responsável em branco. A atribuição é feita por movimentação ou pela regra de entrega de um chamado.
- O formulário usa os campos do tipo para mostrar IMEI no celular e ICCID no chip. A leitura registra o código como identificador do ativo e no campo correspondente.
- O modo em lote recebe uma leitura por linha, numera a lista e grava todos os itens numa transação. Tipos com campos individuais obrigatórios, como o chip com número de linha, usam o cadastro individual.
- Rotas existentes: `GET /ativos/novo?lote=true` abre o modo em lote, e `POST /ativos/novo` recebe a lista. O esquema SQLite segue o contrato das etapas anteriores.
- Validação: teste HTTP com banco temporário cobriu cadastro por lote, duplicidade, IMEI inválido, estoque, edição, entrega e cadastro de chip. Para validar com o equipamento, abra Ativos > Novo ativo > Cadastrar em lote e leia códigos com um leitor que envie Enter.

### Número da linha vinculado após a entrada em estoque

- Arquivos alterados: `app/modules/ativos/service.py`, `app/modules/ativos/routes.py`, `app/templates/ativos/form.html` e `PROGRESSO_ETAPAS.md`.
- A entrada de celulares e chips deixa o número da linha em branco. O campo aparece como opcional em Editar ativo, para preenchimento posterior.
- Chips podem entrar em lote por ICCID, com a operadora em comum. As rotas GET e POST de `/ativos/novo` continuam atendendo o cadastro individual e em lote.
- Validação com banco temporário: lote de dois chips entrou em estoque sem linha nem responsável e foi possível salvar o número depois pela edição.

### Centro de custo (CR) como localização do ativo

- Arquivos alterados: `app/modules/configuracao/service.py`, `app/modules/ativos/service.py`, `app/templates/configuracao/index.html`, `app/templates/ativos/form.html`, `app/templates/ativos/index.html`, `app/templates/ativos/detail.html` e `PROGRESSO_ETAPAS.md`.
- O CR usa o cadastro de hierarquias. Informe o código como texto para preservar zeros à esquerda. Os seletores e a ficha mostram código e nome, e a busca de ativos aceita ambos.
- As rotas existentes e o esquema SQLite atendem o fluxo. Em Configurações > Hierarquias, crie a lista Centros de Custo (CR) ao cadastrar o primeiro centro. Em Ativos, selecione o CR no cadastro ou na movimentação.
- Validação: banco temporário confirmou cadastro em lote, consulta pelo código e nome, filtro, exibição na ficha e entrega com o CR 0509.

### Usuários dos ativos e seleção por disponibilidade no chamado

- Arquivos alterados: serviços e rotas de ativos e chamados, regras de chamados, serviço de configurações, telas de ativos e chamados e PROGRESSO_ETAPAS.md. Nova tela em `app/templates/ativos/users.html`.
- Rotas adicionadas: GET e POST de `/ativos/usuarios` para cadastrar e consultar por matrícula. O cadastro usa `app_settings`, com uma chave por matrícula, preservando as nove tabelas. Vínculos atuais e históricos são consultados nas tabelas de ativos e movimentações.
- Os seletores do chamado aceitam o status configurado para entrada em estoque, sem responsável e sem reserva de outro chamado aberto. A mesma regra é conferida após o envio. O botão de desvincular do chamado libera apenas a reserva. A movimentação Devolução ao estoque encerra o vínculo com o usuário.
- Cadastre a pessoa em Ativos > Usuários. Na abertura do chamado, o técnico pode escolher a matrícula e usar o CR da pessoa. Nas fases com regras de entrega, esses dados aparecem como sugestões nos campos correspondentes.
- Validação HTTP em banco temporário: cadastro, matrícula duplicada, ativos em estoque, bloqueio de ativos em uso, reserva, usuário e CR no chamado, entrega, perfil, histórico e devolução. Responsáveis antigos registrados apenas como texto continuam no histórico existente.

### Atalho de usuários no cabeçalho e filtros

- Arquivos alterados: `app/templates/base.html`, templates de listagem de ativos e chamados, rotas e serviços dos dois módulos e PROGRESSO_ETAPAS.md.
- O cabeçalho tem um único botão Usuários, visível em qualquer tamanho de tela. O atalho duplicado da lista de ativos foi removido.
- Os filtros aceitam a opção Todos e mantêm os valores da busca na paginação. A página é ajustada antes da consulta se ficar fora do intervalo de resultados. Nenhuma rota foi adicionada.
- Validação com banco temporário: requisições de filtros vazios e combinados, paginação, buscas com caracteres especiais e um único botão Usuários no cabeçalho.

### Posição do botão Usuários

- Ajuste em `app/templates/base.html` e `PROGRESSO_ETAPAS.md`. O botão Usuários fica junto da navegação, logo após Ativos, e continua visível no cabeçalho compacto.
- Validação no servidor local: Ativos e Usuários exibem um único botão no cabeçalho, com a página atual indicada. Nenhuma rota adicionada.


### Página de usuários

- Removido o link Voltar aos ativos de `app/templates/ativos/users.html`. A navegação usa o cabeçalho. Nenhuma rota adicionada.
- GET /ativos/usuarios validado no servidor local.


### Cadastro de CR ao adicionar usuário

- Arquivos alterados: `app/modules/configuracao/service.py`, `app/modules/ativos/service.py`, `app/modules/ativos/routes.py`, `app/templates/ativos/users.html` e `PROGRESSO_ETAPAS.md`.
- POST /ativos/usuarios aceita um CR existente ou o código e nome de um novo CR. O novo centro entra na lista Centros de Custo (CR) na mesma transação que grava o usuário. Nenhuma rota adicionada.
- Validação com banco temporário: criação, reutilização, zero à esquerda, conflito de nome e reversão quando a matrícula já existe.

### Correções da revisão geral

- Ativos, usuários e CRs: validação de identificador na criação e edição, baixa com histórico e anexos, proteção contra exclusão de CR em uso, edição de usuário por matrícula com histórico dos nomes anteriores e bloqueio de movimentação manual enquanto houver reserva. Foram alterados os serviços, as rotas e as telas de ativos e configurações.
- Chamados e modelos: validação de vínculo nas entregas automáticas, tipos de estoque exigidos pelo modelo, proteção de etapas encerradas, revalidação de reservas ao reabrir, busca por código ou modelo e seleção múltipla na abertura. Em app/database.py, uma atualização única instala os modelos de aparelho e chip separados e reaproveita o kit padrão existente. Os chamados criados antes da atualização mantêm seus dados.
- Armazenamento: importação validada antes de gravar, código e nome do CR nos exports de ativos, ZIP com banco e anexos, compatibilidade para baixar backups antigos em .db e instruções para testar a restauração em uma pasta separada.
- Rede e inicialização: iniciar.bat usa localhost por padrão e instala dependências somente quando faltarem. app/main.py exige a senha da equipe para acesso pela rede quando SUPORTE_TI_PASSWORD está definida e bloqueia alterações originadas de outro site. A tela de rede explica como definir a senha no PowerShell. O usuário do navegador é equipe.
- Rota adicionada: POST /ativos/usuarios/editar. As rotas de baixa, criação de backups e abertura de chamados continuam com os caminhos existentes.
- Testes: executar .venv/Scripts/python.exe -m unittest discover -s tests -v. A suíte usa banco temporário, incluindo restauração do ZIP e download do anexo pelo aplicativo. No Edge, a seleção de dois ativos criou os dois campos para envio no mesmo chamado.
- Versionamento: .gitignore preserva dados, anexos, backups e ambiente virtual fora do Git. A configuração de senha fica no ambiente e não deve ser salva nos arquivos do projeto.

### Cadastro rápido no atendimento

- A abertura e a ficha do chamado têm uma guia interna para cadastrar usuário (incluindo novo CR), linha e ativo. A guia reutiliza o cadastro de ativos e usuários e devolve o registro à seleção sem recarregar o formulário do chamado.
- Rotas: GET e POST de /ativos/novo e /ativos/usuarios aceitam rapido=true. Novas rotas GET e POST de /chamados/cadastro-linha e POST de /chamados/{ticket_id}/contatos.
- As linhas ficam em app_settings por número normalizado. A linha escolhida é gravada no estado do chamado e sugerida no campo de checklist de linha ativada, quando presente e vazio. O ativo entra em estoque e pode ser vinculado conforme os tipos aceitos pelo modelo.
- Arquivos alterados: serviços de chamados e configuração, rotas de chamados e ativos, app/static/js/app.js, layout base, formulários de ativos e usuários, telas de abertura e detalhe de chamados e testes de fluxo. Novos templates chamados/quick_dialog.html, quick_line.html e quick_done.html.
- Validação: dez testes passaram no banco temporário. No Edge, o cadastro real da linha pela guia atualizou o seletor, fechou o painel e preservou o título já digitado.

### Fluxo mais simples para abrir e executar atendimentos

- Chamados: lista organizada por situação, busca por número ou usuário e indicação da etapa atual. A abertura separa os dados principais dos itens, guarda detalhes opcionais em uma seção e oferece cadastros rápidos junto aos respectivos campos.
- Trocar o tipo ou buscar no estoque atualiza apenas a seleção de itens, mantendo o rascunho. Itens incompatíveis continuam na lista com um aviso de remoção. Caso o envio falhe, a abertura preserva os dados e os itens escolhidos.
- Na ficha do chamado, a etapa atual e a próxima ação ficam em destaque. Itens, usuário, CR, linha, anexos e histórico têm seções próprias. As ações de estoque atualizam apenas o painel de itens e a pendência correspondente, preservando os campos da etapa.
- O rascunho é salvo quando uma conclusão encontra pendências. Pausar pela etapa guarda o progresso e deixa a etapa em leitura até Retomar atendimento.
- Arquivos alterados: templates chamados/index.html, new.html e detail.html, app/static/js/app.js, serviço de ativos, rotas e serviço de chamados, tests/test_fluxos.py e este registro. Nenhuma rota ou tabela adicionada.
- Validação: 12 testes automatizados passaram. No Edge a 420 px, a troca do tipo e a busca preservaram o rascunho, e adicionar um item preservou a anotação da etapa. A 1280 px, um item incompatível recebeu aviso sem sair da lista.

### Construtor de modelos simplificado

- Em Chamados > Modelos, a criação começa apenas pelo nome e abre um rascunho vazio. Depois de adicionar uma etapa, é possível abrir uma prévia e disponibilizar o modelo em Chamados. Também é possível copiar um modelo para rascunho ou retirar sua disponibilidade.
- O editor apresenta uma etapa por vez com O que fazer, O que preencher e Ao concluir. Tarefas, perguntas e ações podem ser adicionadas, editadas e removidas no próprio painel. Etapas, tarefas, perguntas e ações podem ser ordenadas arrastando ou usando as setas.
- As ações guiadas cobrem mudança de situação, entrega, devolução, cópia de resposta e combinação de ações. Registrar entrega pode criar as perguntas obrigatórias Quem recebe? e CR de destino. Perguntas usadas por uma ação ficam protegidas contra remoção acidental.
- Novas rotas: POST /modelos/{id}/disponibilidade e POST /modelos/{id}/fases/{phase_id}/regras/reordenar. O editor usa as tabelas e rotas de manutenção existentes. A gravação do roteiro verifica se houve outra edição antes de atualizar.
- Arquivos da etapa: serviço e rotas de modelos, templates modelos_chamado/index.html, editor.html e forms.html, lista de chamados, JavaScript de ordenação e tests/test_fluxos.py.
- Validação: 13 testes automatizados passaram, incluindo criação do rascunho, montagem, prévia, publicação e entrega feita por um chamado que usa o modelo novo. No Edge, a ordenação, a prévia atualizada e o formulário de entrega foram conferidos nas larguras úteis de 492 e 1256 px.

### Acompanhamento do chamado e entrega por item

- A ficha tem um painel de Acompanhamento que reúne pessoa de referência, linha, destinatários, entregas efetivas e respostas e observações por etapa. Os dados da etapa atual são salvos conforme o preenchimento e permanecem visíveis ao avançar. Entregas concluídas são exibidas a partir das movimentações do chamado.
- O modelo Entrega de aparelho ou chip é instalado uma vez quando os tipos padrão aceitam o status Em uso. O mesmo chamado permite apenas aparelho, apenas chip ou uma entrega mista. Cada item pode ter um destinatário diferente e usa o CR desse usuário na entrega.
- O vínculo de um segundo aparelho com o mesmo usuário é bloqueado na escolha do destinatário, na conclusão do chamado e na movimentação manual. O aparelho atual deve ser devolvido primeiro. O chip pode ser entregue à mesma pessoa.
- Nova rota POST /chamados/{id}/ativos/{asset_id}/destinatario. O salvamento automático usa a rota existente de processamento de etapa com action_mode=save_inline. Os destinatários ficam no estado do chamado e a entrega realizada continua no histórico de movimentações. Nenhuma tabela adicionada.
- Arquivos: banco, serviços de ativos, modelos e chamados, motor de regras, rotas de chamados, templates new.html, detail.html e followup.html, JavaScript da interface e tests/test_fluxos.py.
- Validação: 15 testes passaram. O Edge confirmou dois destinatários e uma anotação no acompanhamento sem navegação. Os testes cobriram histórico após devolução, entregas mistas e avulsas e bloqueio concorrente de outro aparelho.

### Acompanhamento à esquerda com cartões editáveis

- A coluna esquerda da ficha mostra um cartão aberto por aparelho ou chip, com identificação, destinatário, CR e observação do item. Para chips, também há seleção e cadastro rápido da linha. A etapa do atendimento fica à direita no computador e depois dos cartões no celular.
- Cada cartão salva seus próprios campos pela rota existente POST /chamados/{id}/ativos/{asset_id}/destinatario. O salvamento atualiza apenas aquele cartão, e o cadastro rápido preenche somente o campo que abriu a guia. As observações ficam em ticket_assets.notes, e a linha planejada é aplicada ao chip quando a entrega for concluída. Nenhuma tabela ou rota adicionada.
- Arquivos alterados: serviço, rotas e motor de regras de chamados, templates detail.html e followup.html, app/static/js/app.js e tests/test_fluxos.py.
- Validação: 15 testes passaram. No Edge, a posição à esquerda foi confirmada, uma linha foi cadastrada pelo cartão do chip e a observação ainda em edição no cartão do aparelho foi preservada.

### Solicitante e transparência da busca de estoque

- A abertura e a ficha identificam explicitamente quem abriu o chamado. O nome pode ser digitado mesmo que a pessoa não esteja cadastrada no estoque. Novos registros distinguem o solicitante dos destinatários dos itens e não preenchem os dados de entrega a partir do solicitante.
- As buscas exibem resultados disponíveis e também indicam quando um item encontrado está em uso, reservado ou é incompatível com o tipo de atendimento. Uma reserva aponta para o chamado correspondente. A regra de disponibilidade continua aplicada na gravação.
- Arquivos alterados: serviços de ativos e chamados, rotas de chamados, templates de abertura, detalhe, acompanhamento e stock_unavailable.html, JavaScript e teste de fluxo. Nenhuma rota ou tabela adicionada.
- Diagnóstico no banco local em leitura: três aparelhos em estoque estavam reservados e um estava em uso. Validação: 16 testes passaram, e o clique em Buscar no Edge mostrou um item reservado e um disponível, preservando o número digitado.

### Linha e ICCID no cartão do chip

- O cartão reúne linha e ICCID. O ICCID começa com o valor do estoque e o valor informado fica salvo no chamado. A linha anotada aparece com Vínculo pendente quando ainda não corresponde ao cadastro do chip.
- O preenchimento do cartão é separado do vínculo efetivo. Concluir a entrega preserva os dados do cartão sem copiar automaticamente a linha informada para o ativo. O processo posterior de conferência e vínculo será definido com a equipe.
- Arquivos alterados: serviço, rotas e motor de regras de chamados, template detail.html, tests/test_fluxos.py e este registro. Nenhuma rota ou tabela adicionada.
- Validação: 16 testes passaram. A entrega preserva linha e ICCID no cartão e mantém os valores anteriores do cadastro de estoque.

### Redesenho da experiência do chamado (passo a passo + resumo ao vivo)

- Início: `/` agora leva direto para a lista de Chamados; o painel com contadores (dashboard.html e `get_dashboard_summary`) foi removido. Cabeçalho com Chamados, Estoque e Pessoas; o botão ☰ guarda os ajustes (roteiros, tipos de item e CRs, backup) em qualquer tamanho de tela. Rodapé removido.
- Novo chamado: primeiro o técnico escolhe o tipo em cartões; depois informa só o número e quem abriu. Aparelhos e chips são escolhidos dentro do chamado. A rota POST /chamados/novo continua aceitando os campos antigos.
- Ficha do chamado: um passo por vez com barra de progresso clicável, dica "Como fazer" e dicas das tarefas sempre visíveis, observação sempre aberta e um único botão "Próximo passo" ou "Concluir chamado". O botão "Salvar para continuar depois" saiu, porque tudo é salvo sozinho com o aviso "✓ Salvo automaticamente".
- À direita fica o "Resumo do chamado", que se preenche ao vivo e destaca em amarelo o que mudou. O botão "Copiar resumo para o sistema da empresa" gera o texto para colar no sistema oficial.
- Aparelhos e chips: cada cartão salva sozinho ao mudar um campo; o botão "Salvar item" saiu. O cadastro rápido de pessoa ou linha já escolhe o valor e salva.
- Repetições removidas: o número do chamado aparecia duas vezes, as abas de etapa repetiam "Etapa atual", e a lista da página inicial repetia a de Chamados. O filtro por tipo saiu porque a busca já procura pelo tipo.
- Termos simplificados: Estoque, Pessoas, Roteiros de chamado, Tipos de item e CRs.
- Os arquivos CSS/JS têm `?v=N` em base.html; aumente N quando alterá-los para o navegador não usar a versão antiga em cache.
- Testes: 16 passaram, com as verificações de texto e posição ajustadas ao novo layout.
- Pendente (com o passo a passo real do usuário): o conteúdo dos roteiros (algumas dicas citam botões que não existem mais) e a unificação da linha telefônica, que hoje fica em 4 lugares.

### Chip dentro do aparelho: aparelho → chip (ICCID) → linha

- Na ficha, o cartão do aparelho traz o bloco "Chip deste aparelho". O chip é escolhido pelo ICCID, entre os do chamado ou os do estoque, e já entra no chamado. Dentro dele fica a "Linha deste chip". Um chip sem aparelho (entrega só de chip) aparece em um cartão próprio, com botões "Colocar no <aparelho>".
- O chip vai sempre para a mesma pessoa que recebe o aparelho onde ele está.
- Na conclusão da entrega, a linha é gravada no chip (`numero_linha`), o chip guarda o IMEI do aparelho (`aparelho_vinculado`) e o aparelho recebe a linha em `linha_vinculada`. Isso substitui o antigo "Vínculo pendente".
- O pareamento fica em `state_json.item_chip_device` e os chips já gravados em `bound_chips`. Nenhuma tabela foi adicionada. Nova rota: POST /chamados/{id}/ativos/{aparelho}/chip (chip_id=0 tira o chip).
- O resumo mostra o chip e a linha dentro do aparelho, e o texto copiado também.
- Testes: 17 passaram, incluindo o novo `test_chip_goes_inside_phone_and_line_goes_to_chip`.

### Roteiro real: Entrega de aparelho + chip (com envio pelos Correios)

- Novo roteiro `kit-aparelho-chip-envio`, instalado uma vez por `_install_kit_shipping_model` em app/database.py. Ele aparece primeiro em Novo chamado. Cada etapa é também a situação do chamado:
  1. **Coletando informações**: S.C.I anexada e assinada, aprovação (diretoria da regional ou Júnior Feltrin, assinada ou por e-mail) e responsável pelo kit.
  2. **Preparando ativos**: aparelho, linha, chip virgem, vínculo da linha ao ICCID na operadora, configuração, chip no aparelho e senha do aparelho. Só avança com aparelho e chip no chamado.
  3. **Preparando envio**: etiquetas, SGTC, empacotar, nota de transferência, postagem PAC e código de rastreio.
  4. **Enviado**: só conclui quando o kit chega. Nesse momento aparelho e chip ficam "Em uso" com o responsável e a linha é gravada no chip.
- Novo tipo de campo `person` ("Pessoa do cadastro"). Ele mostra nome, matrícula, CR, e-mail e endereço. Itens sem destinatário vão para essa pessoa (`kit_recipient` em service.py).
- Nova marcação de etapa `requires_items`: exige os itens naquela etapa. A marcação `show_labels` mostra o botão "Imprimir etiquetas".
- Pessoas ganharam e-mail e endereço de entrega. O cadastro de celular ganhou o campo "Nº do aparelho", que aparece nos cartões e no estoque.
- Etiquetas: GET /chamados/{id}/etiquetas, com envelope do chip (linha e CR), caixa (senha) e kit (responsável, linha, CR e chamado).
- Rastreio: o código aparece no chamado com o botão "Copiar código e abrir os Correios". A API oficial (Rastro) exige contrato com os Correios e chave de acesso CWS, e só rastreia objetos desse contrato. A atualização automática depende dessa confirmação.
- Pendentes do usuário: o passo a passo de configuração do aparelho, o passo a passo do sistema da operadora (vínculo da linha ao ICCID), o IMEI/numeração dos aparelhos e dados cadastrais que possam faltar.
- Testes: 18 passaram, incluindo `test_kit_shipping_flow_from_sci_to_arrival`.

### Roteiros pelo Manual Sapore (26/11/2026) e passo a passo de modem

- A migração `roteiros_sapore_v2` em `_install_kit_shipping_model` (app/database.py) atualiza o roteiro **Entrega de aparelho + chip** e cria o roteiro **Envio de modem / roteador**. Chamados já abertos mantêm a cópia antiga do roteiro.
- **Aparelho + chip** tem 4 etapas:
  1. **Coletando informações**: motivo e aprovação (SCI, e-mail do Júnior Feltrin, SC+SCI ou memorando), cargo elegível, "precisa mesmo?" e responsável.
  2. **Configurando ativos**: aparelho, chip virgem, linha de estoque (CR 1601), bloqueio no MVE e no Vivo Gestão, ativação no MVE, chip no celular, Navita EMM, apps, PIN por último e teste de internet.
  3. **Preparando envio**: vínculo no SGTC, planilha de IMEI, termo de responsabilidade, etiquetas, embalar, NF de simples remessa (APOIO UNI), NF na caixa, Malote e NF anexada no Qualitor.
  4. **Enviado**: texto padrão de encerramento com botão de copiar, rastreio opcional e recebimento.
- **Modem** tem 5 etapas: Coletando informações (com o modelo do modem), Cadastrando (planilha Vivo BOX e SGTC: usuário, roteador e vínculo), Configurando modem (endereços de Vivo Box, Claro ZTE e FWA Huawei), Preparando envio e Enviado.
- A coleta só termina com o cadastro do responsável completo: cargo, e-mail, endereço e CR. Pessoas ganharam o campo "Cargo".
- Nova marcação de etapa `closing_text` (texto padrão + botão Copiar). As etiquetas ganharam a de endereçamento, e a etiqueta de senha só aparece em roteiros que têm senha.
- Segurança: senhas de modem e PIN padrão não ficam no código nem no Git, ficam com o time de Telecom. Um teste garante isso.
- Testes: 19 passaram.

### Roteiros de chip e passos do FWA (imagens interpretadas)

- A migração `roteiros_sapore_v3` cria dois roteiros e atualiza os existentes:
  - **Envio de chip** (Manual, seção 7) tem 4 etapas:
    1. **Coletando informações**: chamado no Qualitor, validação, uso (celular, totem ou modem), operadora (Vivo padrão; Claro só com o Laércio), origem da linha e responsável.
    2. **Preparando chip**: linha de estoque e chip virgem, Claro (opcional, com pausa), bloqueio no MVE e no Vivo Gestão, ativação e planilha SIM.
    3. **Preparando envio**: SGTC, termo, endereço confirmado, etiquetas, Malote e NF se for junto com outro item.
    4. **Enviado**: texto "O chip foi enviado…".
  - **Troca de chip danificado** tem 4 etapas: foto e linha do chip danificado; chip virgem com a linha ativada; envio por SEDEX com registro no Qualitor; e na última, além do recebimento, o descarte do chip antigo.
- Modem FWA (5G CPE 5s), lido das imagens do passo a passo: login em 192.168.8.1, "5 GHz preferencial" ligado, rede renomeada para Sapore (a rede 5 GHz vira Sapore_5G), senha padrão nas duas redes, Avançar e tela Início com VIVO 5G/4G e dois ✓. Foi criada a tarefa "Modem conectado".
- O texto do documento do FWA diz para manter o nome da rede, mas a imagem e o manual (6.3) mostram a rede "Sapore". Foi seguida a imagem.
- Testes: 20 passaram. Um teste garante que nenhum roteiro contém senha.

### Interface mais profissional e menos cliques no acompanhamento

- Topo do chamado: o número copia com um clique, mostra para quem é (com o CR) e quem abriu, a situação atual e as **etapas com nome**. Clicar em uma etapa mostra os detalhes dela.
- **Aparelhos e chips** ficam dentro da etapa que pede itens (`items_here` na rota), antes das tarefas. O cartão fica escondido nas etapas sem itens. O trecho está em `templates/chamados/_items.html`.
- Adicionar item: a busca é ao vivo (Nº, IMEI, ICCID ou modelo) e cada resultado tem **"+ Adicionar" de 1 clique**. O cadastro rápido de um item já faz a busca por ele.
- Linha: o técnico digita direto e a linha é **cadastrada sozinha** (a rota de destinatário chama `register_phone_line`). O resumo e as etiquetas mostram a linha formatada pelo filtro Jinja `fone`, por exemplo (19) 99876-5432.
- Pessoa do kit: cargo, e-mail e endereço são editáveis no próprio cartão, e o que falta fica em laranja. Nova rota: POST /chamados/{id}/pessoa.
- O rodapé da etapa mostra "X de Y tarefas obrigatórias". Os anexos ficam sempre visíveis e enviam ao escolher o arquivo. O histórico fica recolhido.
- A lista de chamados virou uma tabela limpa: número, tipo, para quem é, etapa atual com barrinha de progresso, e abas com contagem.
- Testes: 20 passaram, com o texto da busca de estoque e as linhas formatadas nas etiquetas ajustados.

### Estoque e Pessoas: telas novas e cadastro em lote por planilha

- **Entrada no estoque** (`templates/ativos/intake.html`, GET/POST /ativos/novo):
  - O tipo é escolhido em abas.
  - "O que é igual para todos" guarda o modelo (com sugestões dos modelos já cadastrados), o CR e os campos comuns.
  - "Os itens" é uma planilha com uma linha por item. As colunas são Nº do aparelho, IMEI/ICCID e os campos individuais (IMEI 2, nº de série, PUK).
  - Aceita colar do Excel. O Enter do leitor pula para a próxima linha. Códigos repetidos ficam em vermelho.
  - Um ou vários itens na mesma tela. O formato antigo (`fixed_codes`) continua aceito.
- `create_assets` ganhou `per_item` (valores por item) e barra Nº do aparelho repetido. Também foram criados `list_models` e `stock_summary`. "Nº do aparelho" virou campo individual.
- **Lista do estoque:** cartões por tipo com disponíveis, em uso e total (clicar filtra), filtros que aplicam sozinhos, "Limpar", Nº do aparelho em destaque e a situação colorida.
- **Pessoas:** lista com busca e o aviso "Falta cargo/e-mail/endereço". Ao lado fica a ficha editável, os itens com a pessoa e o histórico. Há "+ Nova pessoa" e **"Cadastrar várias (Excel)"** (POST /ativos/usuarios/lote): o CR é achado pelo código e criado se vier com nome. As linhas com erro voltam preenchidas para corrigir.
- O componente `gridTable` em app.js é compartilhado pelas duas planilhas.
- Testes: 21 passaram, incluindo `test_stock_grid_and_people_batch`.

### Gestão de itens: vínculos, busca geral e transferência/devolução/perda

- **Roteiros de gestão** (migração `fluxos_gestao_ativos_v1`, Manual 4.2, 5.1, 5.2 e 5.3), todos com `"asset_source": "holder"`, ou seja, itens que estão com pessoas:
  - **Transferência para outro colaborador**: a regra nova "Transferência" muda o dono sem exigir devolução antes e continua barrando dois aparelhos para a mesma pessoa.
  - **Devolução para a sede**: o item fica Pendente de recolhimento e depois volta ao estoque.
  - **Perda, roubo ou furto**: o item fica Perdido / Roubado.
  - **Aparelho danificado**: o item fica Quebrado / Danificado.
  - **Desligamento de colaborador**: os itens ficam Pendentes de recolhimento e depois voltam ao estoque.
- Situações novas nos tipos de celular, chip e modem: Pendente de recolhimento, Quebrado / Danificado e Perdido / Roubado.
- O motor aceita itens com pessoa nesses roteiros (`_linkable_asset`). Na tela do chamado, a busca mostra os itens da pessoa e o cartão mostra "Com Fulano". `kit_label` dá o nome certo da pessoa (Novo responsável, Quem devolve...).
- **Ficha do item** (`templates/ativos/detail.html`):
  - topo: com quem está (cargo, CR, e-mail e endereço) e aviso "Em atendimento" com link;
  - **ações em 1 clique** (pede só o nº do Qualitor) via POST /ativos/{id}/acao;
  - **Ligado a**: aparelho → chip → linha;
  - histórico em linha do tempo, chamados, dados, anexos e o ajuste manual recolhido.
- **Ficha da pessoa**: as ações valem para todos os itens dela (POST /ativos/usuarios/acao).
- **Busca geral** (GET /buscar, caixa no topo e tecla "/"): acha pessoas (com os itens), itens (Nº, IMEI, ICCID e linha, inclusive só os dígitos) e chamados ligados.
- Os filtros Jinja ficam em `app/filters.py` (`fone`) e valem para todas as telas.
- Testes: 22 passaram, incluindo `test_asset_management_flows_and_global_search`.

### Busca com filtros e vários termos; filtros de chamados; configurações

- **Busca geral** (`search_everything(texto, escopo)` e /buscar?em=...):
  - Abas de filtro: Tudo, Pessoas, Itens, Linhas, ICCID, IMEI, Nº do aparelho, CR e Chamados.
  - Linhas, ICCID, IMEI e Nº buscam no campo certo do item, e a linha aceita qualquer formatação.
  - CR mostra as pessoas e os itens daquele CR.
  - Linhas cadastradas que ainda não estão em nenhum chip também aparecem.
  - **Vários de uma vez**: cola-se uma lista (por linha, vírgula, ; ou tab) e aparece "X buscados · Y encontrados · Z não encontrados", termo a termo, com o botão "Copiar os não encontrados".
- **Lista de chamados**: filtro por tipo, "Só os meus" (técnico atual), vários números de chamado de uma vez, e o técnico com a data em cada linha. `list_tickets` ganhou `technician` e aceita vários números.
- **Configurações**:
  - título e abas em português simples (Tipos de item, CRs e locais, Equipe e sistema);
  - "Novo tipo de item" fica recolhido;
  - cada CR mostra 👤 pessoas · 📱 itens, com link para a busca;
  - filtro na lista e "Cadastrar vários (colar do Excel)" via POST /configuracao/hierarquias/lote, que ignora códigos já existentes.
- Testes: 23 passaram, incluindo `test_scoped_and_multi_search_ticket_filters_and_cr_batch`.

### Menus de CR só com CRs

- `config_service.list_cr_options()` monta os menus de CR com a lista "Centros de Custo (CR)". Locais de outras listas (Localização, Operadoras) só aparecem se algum item, pessoa ou chamado já usa. Se a lista de CRs estiver vazia, mostra tudo.
- Passaram a usá-la todas as telas com menu de CR: estoque, entrada, ficha, pessoas, abertura e ficha do chamado, e editor de roteiros. Os nomes já salvos continuam aparecendo, porque `hierarchy_by_id` segue com todas as listas.
- Com os dados atuais, os menus caem de 11 para 2 opções: 0000 - Teste Teste e MATRIZ (que já está em uso).
- Testes: 24 passaram, incluindo `test_cr_menus_show_only_crs_and_keep_used_places`.
