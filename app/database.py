import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Generator, List

from app.config_loader import ensure_data_directories


def now_iso() -> str:
    """Retorna data/hora atual em formato ISO legível."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_db_path() -> Path:
    """Retorna o caminho completo do arquivo sistema.db."""
    dirs = ensure_data_directories()
    return dirs["db_path"]


def get_connection() -> sqlite3.Connection:
    """Abre conexão SQLite com modo WAL, chaves estrangeiras e busy_timeout."""
    db_path = get_db_path()
    conn = sqlite3.connect(str(db_path), timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


@contextmanager
def db_session() -> Generator[sqlite3.Connection, None, None]:
    """Context manager seguro que faz commit automático ou rollback em caso de erro."""
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


SCHEMA_SQL = """
-- 5.1 Configurações gerais da aplicação
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 5.2 Tipos de ativo configuráveis e seus campos/status em JSON
CREATE TABLE IF NOT EXISTS entity_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    icon TEXT DEFAULT 'smartphone',
    description TEXT DEFAULT '',
    fields_schema TEXT NOT NULL,
    statuses_schema TEXT NOT NULL,
    sort_order INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 5.3 Hierarquias livres em árvore (ex: Localização/Setor, Operadoras/Planos)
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
CREATE INDEX IF NOT EXISTS idx_hierarchy_tree ON hierarchy_nodes(tree_name, parent_id, sort_order);

-- 5.4 Ativos cadastrados (preparado para +1.000 itens)
CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type_id INTEGER NOT NULL REFERENCES entity_types(id) ON DELETE RESTRICT,
    tag_code TEXT NOT NULL,
    display_name TEXT NOT NULL,
    status_key TEXT NOT NULL,
    current_holder TEXT DEFAULT '',
    hierarchy_id INTEGER NULL REFERENCES hierarchy_nodes(id) ON DELETE SET NULL,
    custom_data TEXT NOT NULL DEFAULT '{}',
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_assets_type ON assets(type_id);
CREATE INDEX IF NOT EXISTS idx_assets_status ON assets(status_key);
CREATE INDEX IF NOT EXISTS idx_assets_tag ON assets(tag_code);
CREATE INDEX IF NOT EXISTS idx_assets_holder ON assets(current_holder);
CREATE INDEX IF NOT EXISTS idx_assets_hierarchy ON assets(hierarchy_id);

-- 5.5 Histórico de movimentações dos ativos
CREATE TABLE IF NOT EXISTS asset_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    movement_type TEXT NOT NULL,
    from_status TEXT DEFAULT '',
    to_status TEXT DEFAULT '',
    from_holder TEXT DEFAULT '',
    to_holder TEXT DEFAULT '',
    from_hierarchy_id INTEGER NULL,
    to_hierarchy_id INTEGER NULL,
    ticket_id INTEGER NULL,
    technician TEXT NOT NULL,
    notes TEXT DEFAULT '',
    details_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_movements_asset ON asset_movements(asset_id, created_at DESC);

-- 5.6 Modelos / Layouts de chamado configuráveis
CREATE TABLE IF NOT EXISTS ticket_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    category TEXT DEFAULT 'Telefonia & Internet',
    description TEXT DEFAULT '',
    icon TEXT DEFAULT 'clipboard-list',
    structure_json TEXT NOT NULL,
    is_active INTEGER DEFAULT 1,
    sort_order INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 5.7 Chamados (instâncias em atendimento / histórico)
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    external_ref TEXT NOT NULL,
    template_id INTEGER NULL REFERENCES ticket_templates(id) ON DELETE SET NULL,
    template_name_snapshot TEXT NOT NULL,
    title TEXT NOT NULL,
    requester_name TEXT DEFAULT '',
    hierarchy_id INTEGER NULL REFERENCES hierarchy_nodes(id) ON DELETE SET NULL,
    technician TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'em_andamento',
    current_phase_index INTEGER DEFAULT 0,
    state_json TEXT NOT NULL,
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT NULL
);
CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status);
CREATE INDEX IF NOT EXISTS idx_tickets_extref ON tickets(external_ref);

-- 5.8 Vínculo múltiplo entre Chamado e Ativos (ex: Celular + Chip + Modem)
CREATE TABLE IF NOT EXISTS ticket_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    asset_role TEXT DEFAULT 'Principal',
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(ticket_id, asset_id)
);

-- 5.9 Anexos e fotos locais
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_type TEXT NOT NULL,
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
"""


def init_db() -> None:
    """Cria as 9 tabelas, índices e popula o seed inicial (apenas se o banco estiver vazio)."""
    with db_session() as conn:
        conn.executescript(SCHEMA_SQL)
        conn.execute("BEGIN IMMEDIATE")
        _seed_initial_data(conn)
        _install_delivery_models(conn)
        _install_item_delivery_model(conn)
        _install_kit_shipping_model(conn)
        _install_asset_flows(conn)


def _seed_initial_data(conn: sqlite3.Connection) -> None:
    """Insere dados iniciais uma única vez quando o banco é criado pela primeira vez."""
    ts = now_iso()

    marker = conn.execute("SELECT value_json FROM app_settings WHERE key = 'initial_seed_done'").fetchone()
    if marker:
        return

    # 1. Configurações Padrão (app_settings)
    cur = conn.execute("SELECT COUNT(*) as c FROM app_settings")
    if cur.fetchone()["c"] == 0:
        default_settings = {
            "system_title": "Suporte TI — Telefonia & Internet",
            "team_members": ["Paulo", "Técnico 2", "Técnico 3"],
            "items_per_page": 25,
        }
        for k, v in default_settings.items():
            conn.execute(
                "INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                (k, json.dumps(v, ensure_ascii=False), ts),
            )

    data_counts = sum(
        conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]
        for table in ("entity_types", "hierarchy_nodes", "assets", "ticket_templates", "tickets")
    )
    if data_counts > 0:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            ("initial_seed_done", json.dumps(True), ts),
        )
        return

    # 2. Tipos de Ativo Iniciais (entity_types) — 100% editáveis pela interface
    cur = conn.execute("SELECT COUNT(*) as c FROM entity_types")
    if cur.fetchone()["c"] == 0:
        default_statuses = [
            {"key": "disponivel", "label": "Disponível em Estoque", "color": "emerald", "is_default": True},
            {"key": "em_uso", "label": "Em Uso", "color": "blue", "is_default": False},
            {"key": "manutencao", "label": "Em Manutenção", "color": "amber", "is_default": False},
            {"key": "reservado", "label": "Reservado / Preparação", "color": "purple", "is_default": False},
            {"key": "baixado", "label": "Baixado / Inativo", "color": "rose", "is_default": False},
        ]

        initial_types: List[Dict[str, Any]] = [
            {
                "slug": "celular-corporativo",
                "name": "Celular Corporativo",
                "icon": "smartphone",
                "description": "Smartphones e aparelhos celulares corporativos entregues aos usuários.",
                "sort_order": 1,
                "fields": [
                    {
                        "key": "marca_modelo",
                        "label": "Marca / Modelo",
                        "field_type": "text",
                        "required": True,
                        "show_in_table": True,
                        "placeholder": "Ex: Samsung Galaxy A54 128GB",
                        "options": [],
                        "sort_order": 1,
                    },
                    {
                        "key": "imei_1",
                        "label": "IMEI 1",
                        "field_type": "text",
                        "required": True,
                        "show_in_table": True,
                        "placeholder": "15 dígitos (digite *#06# no aparelho)",
                        "options": [],
                        "sort_order": 2,
                    },
                    {
                        "key": "imei_2",
                        "label": "IMEI 2",
                        "field_type": "text",
                        "required": False,
                        "show_in_table": False,
                        "placeholder": "15 dígitos (opcional)",
                        "options": [],
                        "sort_order": 3,
                    },
                    {
                        "key": "numero_serie",
                        "label": "Número de Série (S/N)",
                        "field_type": "text",
                        "required": False,
                        "show_in_table": False,
                        "placeholder": "Serial do fabricante",
                        "options": [],
                        "sort_order": 4,
                    },
                    {
                        "key": "linha_vinculada",
                        "label": "Número da Linha em Uso",
                        "field_type": "text",
                        "required": False,
                        "show_in_table": True,
                        "placeholder": "Ex: (11) 99999-0000",
                        "options": [],
                        "sort_order": 5,
                    },
                    {
                        "key": "possui_capa_pelicula",
                        "label": "Com Capa e Película?",
                        "field_type": "boolean",
                        "required": False,
                        "show_in_table": False,
                        "placeholder": "",
                        "options": [],
                        "sort_order": 6,
                    },
                    {
                        "key": "carregador_entregue",
                        "label": "Carregador Original Entregue?",
                        "field_type": "boolean",
                        "required": False,
                        "show_in_table": False,
                        "placeholder": "",
                        "options": [],
                        "sort_order": 7,
                    },
                    {
                        "key": "fim_garantia",
                        "label": "Vencimento da Garantia",
                        "field_type": "date",
                        "required": False,
                        "show_in_table": False,
                        "placeholder": "",
                        "options": [],
                        "sort_order": 8,
                    },
                ],
                "statuses": default_statuses,
            },
            {
                "slug": "chip-sim-linha",
                "name": "Chip SIM / Linha Móvel",
                "icon": "sim-card",
                "description": "Chips físicos (SIM Card) ou eSIM com linhas de voz e dados das operadoras.",
                "sort_order": 2,
                "fields": [
                    {
                        "key": "numero_linha",
                        "label": "Número da Linha (DDD + Número)",
                        "field_type": "text",
                        "required": True,
                        "show_in_table": True,
                        "placeholder": "Ex: (11) 98888-7777",
                        "options": [],
                        "sort_order": 1,
                    },
                    {
                        "key": "iccid",
                        "label": "ICCID do Chip (20 dígitos)",
                        "field_type": "text",
                        "required": True,
                        "show_in_table": True,
                        "placeholder": "Ex: 8955...",
                        "options": [],
                        "sort_order": 2,
                    },
                    {
                        "key": "operadora",
                        "label": "Operadora",
                        "field_type": "select",
                        "required": True,
                        "show_in_table": True,
                        "placeholder": "Selecione a operadora",
                        "options": ["Vivo", "Claro", "TIM", "Outra"],
                        "sort_order": 3,
                    },
                    {
                        "key": "plano_franquia",
                        "label": "Plano / Franquia de Dados",
                        "field_type": "select",
                        "required": False,
                        "show_in_table": True,
                        "placeholder": "Selecione o plano",
                        "options": ["Voz + 10GB", "Voz + 20GB", "Voz + 50GB", "Dados M2M / Modem 100GB", "Somente Voz"],
                        "sort_order": 4,
                    },
                    {
                        "key": "puk",
                        "label": "Código PUK / PIN",
                        "field_type": "text",
                        "required": False,
                        "show_in_table": False,
                        "placeholder": "Ex: PUK 12345678",
                        "options": [],
                        "sort_order": 5,
                    },
                    {
                        "key": "esim",
                        "label": "É eSIM (Chip Virtual)?",
                        "field_type": "boolean",
                        "required": False,
                        "show_in_table": False,
                        "placeholder": "",
                        "options": [],
                        "sort_order": 6,
                    },
                ],
                "statuses": default_statuses,
            },
            {
                "slug": "modem-roteador",
                "name": "Modem / Roteador 4G/5G",
                "icon": "router",
                "description": "Modems USB, Roteadores CPE 4G/5G com chip e links móveis de contingência/internet.",
                "sort_order": 3,
                "fields": [
                    {
                        "key": "marca_modelo",
                        "label": "Marca / Modelo do Equipamento",
                        "field_type": "text",
                        "required": True,
                        "show_in_table": True,
                        "placeholder": "Ex: Huawei B310 / Intelbras GX 3000",
                        "options": [],
                        "sort_order": 1,
                    },
                    {
                        "key": "imei_serial",
                        "label": "IMEI / Serial do Modem",
                        "field_type": "text",
                        "required": True,
                        "show_in_table": True,
                        "placeholder": "IMEI ou S/N impresso na etiqueta",
                        "options": [],
                        "sort_order": 2,
                    },
                    {
                        "key": "operadora_link",
                        "label": "Operadora / Link",
                        "field_type": "select",
                        "required": False,
                        "show_in_table": True,
                        "placeholder": "",
                        "options": ["Vivo Empresas", "Claro Empresas", "TIM Empresas", "Starlink / Outro"],
                        "sort_order": 3,
                    },
                    {
                        "key": "ssid_wifi",
                        "label": "Nome da Rede Wi-Fi (SSID)",
                        "field_type": "text",
                        "required": False,
                        "show_in_table": True,
                        "placeholder": "Ex: CORP-WIFI-FILIAL02",
                        "options": [],
                        "sort_order": 4,
                    },
                    {
                        "key": "senha_wifi_admin",
                        "label": "Senha Wi-Fi / IP Admin",
                        "field_type": "text",
                        "required": False,
                        "show_in_table": False,
                        "placeholder": "Ex: IP 192.168.8.1 | Wi-Fi: ***",
                        "options": [],
                        "sort_order": 5,
                    },
                ],
                "statuses": default_statuses,
            },
        ]

        for et in initial_types:
            conn.execute(
                """
                INSERT INTO entity_types
                (slug, name, icon, description, fields_schema, statuses_schema, sort_order, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    et["slug"],
                    et["name"],
                    et["icon"],
                    et["description"],
                    json.dumps(et["fields"], ensure_ascii=False),
                    json.dumps(et["statuses"], ensure_ascii=False),
                    et["sort_order"],
                    ts,
                    ts,
                ),
            )

    # 3. Hierarquias Iniciais (hierarchy_nodes)
    cur = conn.execute("SELECT COUNT(*) as c FROM hierarchy_nodes")
    if cur.fetchone()["c"] == 0:
        # Árvore 1: Localização / Setor
        cur_matriz = conn.execute(
            "INSERT INTO hierarchy_nodes (tree_name, parent_id, name, code, sort_order, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("Localização / Setor", None, "Matriz / Sede Principal", "MATRIZ", 1, ts),
        )
        matriz_id = cur_matriz.lastrowid

        sub_setores = [
            ("TI — Telefonia & Redes (Estoque)", "TI-TEL", 1),
            ("Comercial / Vendas Externas", "COM", 2),
            ("Operações / Campo", "OPS", 3),
            ("Diretoria & Financeiro", "DIR", 4),
        ]
        for s_name, s_code, s_order in sub_setores:
            conn.execute(
                "INSERT INTO hierarchy_nodes (tree_name, parent_id, name, code, sort_order, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                ("Localização / Setor", matriz_id, s_name, s_code, s_order, ts),
            )

        conn.execute(
            "INSERT INTO hierarchy_nodes (tree_name, parent_id, name, code, sort_order, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("Localização / Setor", None, "Filial / Unidade Remota", "FILIAL-01", 2, ts),
        )

        # Árvore 2: Contratos & Operadoras
        cur_vivo = conn.execute(
            "INSERT INTO hierarchy_nodes (tree_name, parent_id, name, code, sort_order, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("Operadoras & Contratos", None, "Vivo Empresas", "VIVO-CORP", 1, ts),
        )
        vivo_id = cur_vivo.lastrowid
        conn.execute(
            "INSERT INTO hierarchy_nodes (tree_name, parent_id, name, code, sort_order, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("Operadoras & Contratos", vivo_id, "Contrato Móvel Voz + Dados 20GB", "VIVO-20G", 1, ts),
        )
        conn.execute(
            "INSERT INTO hierarchy_nodes (tree_name, parent_id, name, code, sort_order, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("Operadoras & Contratos", None, "Claro Empresas", "CLARO-CORP", 2, ts),
        )
        conn.execute(
            "INSERT INTO hierarchy_nodes (tree_name, parent_id, name, code, sort_order, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("Operadoras & Contratos", None, "TIM Empresas", "TIM-CORP", 3, ts),
        )

    # 4. Modelos (Layouts) de Chamado Iniciais (ticket_templates) — já prontos para Etapas 3 e 4
    cur = conn.execute("SELECT COUNT(*) as c FROM ticket_templates")
    if cur.fetchone()["c"] == 0:
        initial_templates = [
            {
                "slug": "entrega-celular-e-chip",
                "name": "Entrega de Celular + Chip Corporativo",
                "category": "Telefonia Móvel",
                "description": "Fluxo completo para preparar aparelho, ativar chip SIM, configurar apps corporativos e colher termo assinado.",
                "icon": "smartphone",
                "sort_order": 1,
                "structure": {
                    "expected_asset_roles": ["Aparelho Celular", "Chip SIM"],
                    "phases": [
                        {
                            "id": "phase_1",
                            "title": "1. Separação e Conferência de Kit (Aparelho + Chip)",
                            "description": "Separar celular e chip no estoque e validar se a linha está ativa na operadora.",
                            "help_text": "Digite *#06# no aparelho para confirmar o IMEI e confira os 20 dígitos do ICCID do chip.",
                            "tasks": [
                                {"id": "t1", "label": "Separar aparelho celular e acessórios (carregador, capa, película)", "required": True, "tip": "Verifique se a bateria está acima de 50%."},
                                {"id": "t2", "label": "Conferir ativação do Chip SIM no portal da operadora", "required": True, "tip": "Confirmar se o plano de dados e voz já está liberado."},
                                {"id": "t3", "label": "Vincular o Aparelho e o Chip SIM a este chamado no topo da tela", "required": True, "tip": "Use o botão 'Vincular Ativo' acima."},
                            ],
                            "fields": [
                                {"key": "numero_linha_entregue", "label": "Número da Linha Ativada", "field_type": "text", "required": True}
                            ],
                            "rules": [],
                        },
                        {
                            "id": "phase_2",
                            "title": "2. Configuração do Aparelho e Testes de Rede",
                            "description": "Inserir o chip, testar dados móveis, ligação e configurar conta corporativa.",
                            "help_text": "Desative o Wi-Fi durante o teste de navegação para garantir que o APN 4G/5G da operadora está funcionando.",
                            "tasks": [
                                {"id": "t4", "label": "Inserir Chip SIM e testar chamada de voz (entrada e saída)", "required": True, "tip": "Ligue para o ramal de suporte para testar o áudio."},
                                {"id": "t5", "label": "Testar navegação 4G/5G com Wi-Fi desligado", "required": True, "tip": "Se não navegar, verifique o APN da operadora e o roaming de dados."},
                                {"id": "t6", "label": "Atualizar sistema e instalar aplicativos padrão da empresa", "required": False, "tip": "Ex: Autenticador, E-mail corporativo, MDM."},
                            ],
                            "fields": [],
                            "rules": [],
                        },
                        {
                            "id": "phase_3",
                            "title": "3. Entrega ao Usuário e Termo de Responsabilidade",
                            "description": "Colher assinatura do termo e entregar o kit ao colaborador.",
                            "help_text": "Ao concluir esta fase, o sistema mudará automaticamente o status do Aparelho e do Chip para 'Em Uso' e atualizará o nome do usuário e setor!",
                            "tasks": [
                                {"id": "t7", "label": "Preencher e colher assinatura no Termo de Responsabilidade", "required": True, "tip": "Você pode tirar uma foto ou anexar o PDF do termo assinado no chamado."},
                                {"id": "t8", "label": "Orientar usuário sobre uso da franquia de dados e suporte", "required": False, "tip": ""},
                            ],
                            "fields": [
                                {"key": "usuario_recebedor", "label": "Nome Completo do Usuário Recebedor", "field_type": "text", "required": True},
                                {"key": "setor_destino_id", "label": "Setor / Localização do Usuário", "field_type": "hierarchy_select", "required": True},
                            ],
                            "rules": [
                                {
                                    "id": "rule_entrega_kit",
                                    "trigger": "on_phase_complete",
                                    "target_asset_role": "ALL",
                                    "action_type": "update_asset",
                                    "set_status": "em_uso",
                                    "set_holder_from_field": "usuario_recebedor",
                                    "set_hierarchy_from_field": "setor_destino_id",
                                    "movement_type": "Entrega",
                                    "movement_note": "Kit entregue automaticamente via conclusão do chamado",
                                }
                            ],
                        },
                    ],
                },
            },
            {
                "slug": "instalacao-modem-internet",
                "name": "Ativação / Entrega de Modem 4G/5G",
                "category": "Internet & Links Móveis",
                "description": "Configuração de roteador/modem móvel com chip de dados, configuração de Wi-Fi e entrega no setor/filial.",
                "icon": "router",
                "sort_order": 2,
                "structure": {
                    "expected_asset_roles": ["Modem 4G/5G", "Chip SIM de Dados"],
                    "phases": [
                        {
                            "id": "phase_1",
                            "title": "1. Preparação do Modem e Chip de Dados",
                            "description": "Inserir chip M2M/Dados no modem, configurar APN e segurança do Wi-Fi.",
                            "help_text": "Troque sempre a senha padrão de administrador do roteador antes de entregar.",
                            "tasks": [
                                {"id": "m1", "label": "Inserir Chip SIM no Modem e aguardar sinal 4G/5G estabilizar", "required": True, "tip": "Verifique os LEDs de nível de sinal no painel do modem."},
                                {"id": "m2", "label": "Configurar SSID (Nome do Wi-Fi) e Senha WPA2/WPA3", "required": True, "tip": "Anote o SSID no cadastro do ativo."},
                                {"id": "m3", "label": "Realizar teste de velocidade (Speedtest)", "required": True, "tip": "Anote a velocidade de Download/Upload nas observações."},
                            ],
                            "fields": [
                                {"key": "velocidade_medida", "label": "Velocidade Medida (Ex: 85 Mbps Down / 25 Mbps Up)", "field_type": "text", "required": True}
                            ],
                            "rules": [],
                        },
                        {
                            "id": "phase_2",
                            "title": "2. Instalação no Local / Entrega ao Responsável",
                            "description": "Posicionar o modem em local com boa cobertura e registrar o responsável.",
                            "help_text": "Evite colocar o modem dentro de racks metálicos fechados para não perder sinal celular.",
                            "tasks": [
                                {"id": "m4", "label": "Conectar equipamentos do setor e validar acesso à internet", "required": True, "tip": ""},
                                {"id": "m5", "label": "Entregar credenciais do Wi-Fi ao responsável pelo local", "required": True, "tip": ""},
                            ],
                            "fields": [
                                {"key": "responsavel_local", "label": "Responsável pelo Modem no Local", "field_type": "text", "required": True},
                                {"key": "local_instalacao_id", "label": "Unidade / Setor Instalado", "field_type": "hierarchy_select", "required": True},
                            ],
                            "rules": [
                                {
                                    "id": "rule_ativar_modem",
                                    "trigger": "on_phase_complete",
                                    "target_asset_role": "ALL",
                                    "action_type": "update_asset",
                                    "set_status": "em_uso",
                                    "set_holder_from_field": "responsavel_local",
                                    "set_hierarchy_from_field": "local_instalacao_id",
                                    "movement_type": "Entrega",
                                    "movement_note": "Modem/Chip ativado e entregue via chamado",
                                }
                            ],
                        },
                    ],
                },
            },
            {
                "slug": "troca-manutencao-aparelho",
                "name": "Devolução ou Manutenção de Aparelho / Troca de Chip",
                "category": "Manutenção & Suporte",
                "description": "Diagnóstico de defeito em celular ou chip, recolhimento para manutenção e retorno ao estoque.",
                "icon": "wrench",
                "sort_order": 3,
                "structure": {
                    "expected_asset_roles": ["Ativo Recolhido"],
                    "phases": [
                        {
                            "id": "phase_1",
                            "title": "1. Diagnóstico e Vistoria Física",
                            "description": "Avaliar estado físico do aparelho/chip e identificar a falha relatada.",
                            "help_text": "Se houver tela trincada ou dano líquido, tire uma foto e anexe ao chamado.",
                            "tasks": [
                                {"id": "d1", "label": "Inspecionar tela, carcaça, conectores e acessórios devolvidos", "required": True, "tip": ""},
                                {"id": "d2", "label": "Remover conta Google / iCloud / MDM antes de formatar ou enviar para assistência", "required": True, "tip": "Fundamental para não bloquear o aparelho por FRP."},
                            ],
                            "fields": [
                                {"key": "laudo_triagem", "label": "Resumo do Defeito / Motivo do Recolhimento", "field_type": "textarea", "required": True}
                            ],
                            "rules": [
                                {
                                    "id": "rule_manutencao",
                                    "trigger": "on_phase_complete",
                                    "target_asset_role": "ALL",
                                    "action_type": "update_asset",
                                    "set_status": "manutencao",
                                    "set_holder_from_field": "",
                                    "set_hierarchy_from_field": "",
                                    "movement_type": "Manutencao",
                                    "movement_note": "Recolhido para triagem/manutenção via chamado",
                                }
                            ],
                        }
                    ],
                },
            },
        ]

        for tpl in initial_templates:
            conn.execute(
                """
                INSERT INTO ticket_templates
                (slug, name, category, description, icon, structure_json, is_active, sort_order, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                """,
                (
                    tpl["slug"],
                    tpl["name"],
                    tpl["category"],
                    tpl["description"],
                    tpl["icon"],
                    json.dumps(tpl["structure"], ensure_ascii=False),
                    tpl["sort_order"],
                    ts,
                    ts,
                ),
            )

    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
        ("initial_seed_done", json.dumps(True), ts),
    )


def _install_delivery_models(conn: sqlite3.Connection) -> None:
    migration = "delivery_models_v1"
    if conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (migration,)).fetchone():
        return

    phone_type, sim_type = "celular-corporativo", "chip-sim-linha"
    existing_types = {row["slug"] for row in conn.execute("SELECT slug FROM entity_types")}
    definitions = (
        ("entrega-so-aparelho", "Entrega de aparelho", [phone_type], ["Aparelho Celular"],
         ["Conferir o IMEI e as condições do aparelho."]),
        ("entrega-so-chip", "Entrega de chip", [sim_type], ["Chip SIM"],
         ["Conferir o ICCID e verificar a ativação do chip."]),
        ("entrega-celular-e-chip", "Entrega de aparelho e chip", [phone_type, sim_type],
         ["Aparelho Celular", "Chip SIM"], ["Conferir o IMEI do aparelho e o ICCID do chip."]),
    )
    ts = now_iso()
    for slug, name, types, roles, checks in definitions:
        if not set(types).issubset(existing_types):
            continue
        row = conn.execute("SELECT structure_json FROM ticket_templates WHERE slug = ?", (slug,)).fetchone()
        if row:
            if slug == "entrega-celular-e-chip":
                structure = json.loads(row["structure_json"])
                is_seed_kit = any(rule.get("id") == "rule_entrega_kit"
                                  for phase in structure.get("phases", [])
                                  for rule in phase.get("rules", []) if isinstance(rule, dict))
                if is_seed_kit and "required_asset_types" not in structure:
                    structure["required_asset_types"] = types
                    conn.execute("UPDATE ticket_templates SET structure_json = ?, updated_at = ? WHERE slug = ?",
                                 (json.dumps(structure, ensure_ascii=False), ts, slug))
            continue

        structure = {
            "required_asset_types": types,
            "expected_asset_roles": roles,
            "phases": [{
                "id": "entregar",
                "title": "Conferência e entrega",
                "tasks": [{"id": f"conferir_{i}", "label": check, "required": True}
                          for i, check in enumerate(checks, 1)],
                "fields": [
                    {"key": "usuario_recebedor", "label": "Usuário que recebe", "field_type": "text", "required": True},
                    {"key": "setor_destino_id", "label": "CR de destino", "field_type": "hierarchy_select", "required": True},
                ],
                "rules": [{
                    "id": "entrega",
                    "trigger": "on_phase_complete",
                    "target_asset_role": "ALL",
                    "action_type": "update_asset",
                    "set_status": "em_uso",
                    "set_holder_from_field": "usuario_recebedor",
                    "set_hierarchy_from_field": "setor_destino_id",
                    "movement_type": "Entrega",
                }],
            }],
        }
        conn.execute("""
            INSERT INTO ticket_templates
            (slug, name, category, description, icon, structure_json, is_active, sort_order, created_at, updated_at)
            VALUES (?, ?, 'Telefonia & Internet', ?, 'smartphone', ?, 1, 0, ?, ?)
        """, (slug, name, "Entrega ao usuário, com atualização do estoque.",
              json.dumps(structure, ensure_ascii=False), ts, ts))

    return_model = conn.execute(
        "SELECT id, structure_json FROM ticket_templates WHERE slug = 'troca-manutencao-aparelho'",
    ).fetchone()
    if return_model:
        structure = json.loads(return_model["structure_json"])
        original_tip = "Se houver tela trincada ou dano líquido, tire uma foto e anexe ao chamado."
        for phase in structure.get("phases", []):
            if phase.get("help_text") == original_tip:
                phase["help_text"] = (
                    "Se o item estiver com um usuário, registre Devolução ao estoque na ficha do ativo "
                    "antes de vinculá-lo a este chamado. " + original_tip
                )
                conn.execute("UPDATE ticket_templates SET structure_json = ?, updated_at = ? WHERE id = ?",
                             (json.dumps(structure, ensure_ascii=False), ts, return_model["id"]))
                break

    conn.execute("INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, 'true', ?)", (migration, ts))


def _install_item_delivery_model(conn: sqlite3.Connection) -> None:
    marker = "item_delivery_model_v1"
    if conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (marker,)).fetchone():
        return
    types = ["celular-corporativo", "chip-sim-linha"]
    configured = {row["slug"]: json.loads(row["statuses_schema"]) for row in conn.execute(
        "SELECT slug, statuses_schema FROM entity_types WHERE slug IN (?, ?)", types,
    )}
    if all(any(status["key"] == "em_uso" for status in configured.get(slug, [])) for slug in types):
        structure = {
            "expected_asset_roles": ["Principal"],
            "allowed_asset_types": types,
            "required_asset_types": [],
            "require_item_recipients": True,
            "phases": [{
                "id": "conferir_entrega",
                "title": "Conferir e entregar",
                "description": "Adicione os aparelhos ou chips e selecione quem recebe cada item.",
                "tasks": [{"id": "conferir_itens", "label": "Conferir os itens e os usuários selecionados", "required": True}],
                "fields": [],
                "rules": [{
                    "id": "entregar_por_item", "trigger": "on_phase_complete", "target_asset_role": "ALL",
                    "action_type": "update_asset", "set_status": "em_uso", "movement_type": "Entrega",
                    "movement_note": "Entrega registrada para o destinatário do item.",
                }],
            }],
        }
        ts = now_iso()
        conn.execute("""
            INSERT INTO ticket_templates
            (slug, name, category, description, icon, structure_json, is_active, sort_order, created_at, updated_at)
            VALUES ('entrega-por-item', ?, 'Telefonia & Internet', ?, 'smartphone', ?, 1, -1, ?, ?)
            ON CONFLICT(slug) DO NOTHING
        """, ("Entrega de aparelho ou chip", "Escolha os itens e quem recebe cada um.",
              json.dumps(structure, ensure_ascii=False), ts, ts))
    conn.execute("INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, 'true', ?)", (marker, now_iso()))


def _install_kit_shipping_model(conn: sqlite3.Connection) -> None:
    """Roteiros reais da equipe (Manual Sapore, 26/11/2026): entrega de aparelho + chip e envio de modem.
    Cada etapa é também a situação do chamado. Senhas de modem e PIN padrão NÃO ficam aqui
    (este arquivo vai para o Git): ficam com o time de Telecom."""
    marker = "roteiros_sapore_v3"
    if conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (marker,)).fetchone():
        return
    ts = now_iso()
    phone_type, sim_type, modem_type = "celular-corporativo", "chip-sim-linha", "modem-roteador"

    # Nº do aparelho (numeração interna, ex.: 93) no cadastro de celulares
    row = conn.execute("SELECT fields_schema FROM entity_types WHERE slug = ?", (phone_type,)).fetchone()
    if row:
        fields = json.loads(row["fields_schema"] or "[]")
        if not any(field["key"] == "numero_aparelho" for field in fields):
            fields.insert(0, {
                "key": "numero_aparelho", "label": "Nº do aparelho", "field_type": "text", "required": False,
                "show_in_table": True, "placeholder": "Ex.: 93", "options": [], "sort_order": 0,
            })
            conn.execute("UPDATE entity_types SET fields_schema = ?, updated_at = ? WHERE slug = ?",
                         (json.dumps(fields, ensure_ascii=False), ts, phone_type))

    def task(key, label, tip="", required=True):
        return {"id": key, "label": label, "required": required, "tip": tip}

    def person_phase(extra_tasks, extra_fields, help_text):
        return {
            "id": "coletando_informacoes",
            "title": "Coletando informações",
            "description": "Só avança com a aprovação e todos os dados de quem recebe preenchidos.",
            "help_text": help_text,
            "tasks": extra_tasks + [
                task("dados_confirmados", "Dados do responsável completos",
                     "Nome completo, cargo, matrícula, CR, e-mail e endereço de entrega. "
                     "Falta algo? Edite o cadastro da pessoa."),
            ],
            "fields": extra_fields + [
                {"key": "responsavel_kit", "label": "Responsável (quem recebe)", "field_type": "person",
                 "required": True},
            ],
            "rules": [],
        }

    closing = ("{item} foi enviado no endereço informado via Teams. Por gentileza, aguardar o prazo de 48 horas "
               "para o código de rastreio; após o prazo, entrar em contato para informarmos o código e assim "
               "acompanhar o objeto. Caso necessário, retirar nas agências dos Correios. "
               "Dúvidas, estou disponível via Teams.")

    def shipping_phases(item_label, extra_sgtc_tasks):
        return [
            {
                "id": "preparando_envio",
                "title": "Preparando envio",
                "description": "Registre no SGTC, etiquete, emita a NF de simples remessa e entregue ao Malote.",
                "help_text": ("Desde 08/06/2026 todo celular ou modem vai com NF de simples remessa entre unidades. "
                              "Gere no APOIO UNI e envie o formulário e a NF de compra/comodato ao Luiz Gustavo Alves "
                              "(Faturamento). Assunto: FORMULÁRIO - NOTA FISCAL - SIMPLES REMESSA ENTRE UNIDADES - "
                              "CR [nº] - [unidade] - [qtd] APARELHO(S)."),
                "show_labels": True,
                "tasks": extra_sgtc_tasks + [
                    task("etiquetas", "Colar as etiquetas", "Use o botão Imprimir etiquetas acima."),
                    task("embalar", "Embalar"),
                    task("nf_remessa", "NF de simples remessa gerada (APOIO UNI) e conferida",
                         "Cópia: Laércio, Daniela, sapore@telegestao.com.br, TI Suporte Internet, "
                         "Lista_Faturamento, Lista_Fiscal e Márcia Reis."),
                    task("nf_na_caixa", "NF dentro da caixa e etiqueta de endereçamento colada"),
                    task("malote", "Entregue ao Malote para postagem nos Correios",
                         "malote.campinas@sapore.com.br"),
                    task("nf_no_chamado", "NF anexada ao chamado no Qualitor"),
                ],
                "fields": [
                    {"key": "nf_simples_remessa", "label": "Nº da NF de simples remessa", "field_type": "text",
                     "required": True},
                ],
                "rules": [],
            },
            {
                "id": "enviado",
                "title": "Enviado",
                "description": "O chamado só termina aqui quando o envio chega em quem recebe.",
                "help_text": "O código de rastreio costuma chegar em até 48 horas depois da postagem.",
                "closing_text": closing.format(item=item_label),
                "tasks": [
                    task("encerrado_qualitor", "Encerrar o chamado no Qualitor com o texto padrão",
                         "Use o botão Copiar texto padrão."),
                    task("recebido", "Recebido pelo responsável", "Confira no rastreio ou com a pessoa."),
                ],
                "fields": [
                    {"key": "codigo_rastreio", "label": "Código de rastreio", "field_type": "text",
                     "required": False, "placeholder": "Ex.: AB123456789BR"},
                    {"key": "data_recebimento", "label": "Data em que chegou", "field_type": "date",
                     "required": False},
                ],
                "rules": [{
                    "id": "entrega_envio", "trigger": "on_phase_complete", "target_asset_role": "ALL",
                    "action_type": "update_asset", "set_status": "em_uso", "movement_type": "Entrega",
                    "movement_note": "Recebido pelo responsável (envio pelos Correios).",
                }],
            },
        ]

    approval_help = ("Novo aparelho: SCI assinada por Diretor, Gerente ou Supervisor Regional, ou e-mail do Júnior "
                     "Feltrin. Perda, roubo ou furto: SC assinada pelo diretor + SCI (ou e-mail do Júnior Feltrin). "
                     "Inauguração: memorando de abertura com quantidade e valor cheio do celular. "
                     "Pode receber: gerência, diretoria, supervisão e técnico de segurança do trabalho volante; "
                     "fora disso, consulte o Laércio.")
    sgtc_link = task("sgtc_vinculo", "SGTC: vincular linha e aparelho ao responsável",
                     "Tire a linha do ESTOQUE TI. Informe nome completo, matrícula, RG, e-mail, CR, "
                     "nº do chamado e data. Uma linha/aparelho tem um único usuário.")
    term = task("termo", "SGTC: emitir o termo de responsabilidade (IMEI, linha e chip)",
                "Vai para assinatura online (15 dias). Pode enviar sem esperar a assinatura, mas cobre se vencer.")

    kit = {
        "expected_asset_roles": ["Principal"],
        "required_asset_types": [phone_type, sim_type],
        "allowed_asset_types": [phone_type, sim_type],
        "require_item_recipients": True,
        "phases": [
            person_phase(
                [
                    task("aprovacao_anexada", "Aprovação anexada no chamado (Qualitor)"),
                    task("cargo_elegivel", "Cargo elegível conferido",
                         "Gerência, diretoria, supervisão ou técnico de segurança do trabalho volante. "
                         "Peça evidência do cargo."),
                    task("precisa_mesmo", "Confirmado que precisa mesmo",
                         "A unidade já tem celular? Por que precisa de outro? Tudo é custo."),
                ],
                [
                    {"key": "motivo", "label": "Motivo do pedido", "field_type": "select", "required": True,
                     "options": ["Novo aparelho para colaborador", "Perda, roubo ou furto", "Inauguração de unidade"]},
                    {"key": "aprovacao", "label": "Aprovação", "field_type": "select", "required": True,
                     "options": ["SCI (Diretor, Gerente ou Supervisor Regional)", "E-mail do Júnior Feltrin",
                                 "SC do diretor + SCI", "Memorando de abertura"]},
                ],
                approval_help,
            ),
            {
                "id": "configurando_ativos",
                "title": "Configurando ativos",
                "description": "Aparelho, chip e linha prontos, configurados e testados.",
                "help_text": ("Em Aparelhos e chips: adicione o aparelho pelo Nº ou IMEI, escolha o chip pelo ICCID "
                              "e, dentro do chip, a linha. Usuário já tem linha? Use a linha atual."),
                "requires_items": True,
                "tasks": [
                    task("escolher_aparelho", "Escolher o aparelho", "Procure pelo Nº do aparelho (ex.: 93) ou pelo IMEI."),
                    task("escolher_chip", "Escolher um chip virgem (se o usuário não tiver)",
                         "Chip virgem fica só no estoque da Telegestão.", required=False),
                    task("escolher_linha", "Escolher uma linha de estoque (CR 1601)"),
                    task("linha_desbloqueada", "Linha sem bloqueio no MVE e no Vivo Gestão",
                         "Confira antes de colocar a linha no chip."),
                    task("ativar_linha", "Ativar a linha no chip pelo MVE e atualizar a planilha de chips (coluna SIM)"),
                    task("chip_no_celular", "Colocar o chip no celular"),
                    task("navita", "Navita EMM: renomear e mover para o grupo do cargo",
                         "Ao ligar, cai em \"Aparelho em Estoque\". No app Navita renomeie com o nome do usuário; "
                         "no painel mova para Gerência ou Diretoria."),
                    task("apps", "Play Store com o e-mail sapore.telecom1 e apps instalados",
                         "WhatsApp, Teams, Outlook etc."),
                    task("pin", "Definir o PIN padrão de desbloqueio por último",
                         "PIN com o time de Telecom. Oriente o usuário a não alterar PIN nem e-mail."),
                    task("testar_internet", "Testar a internet"),
                ],
                "fields": [
                    {"key": "senha_aparelho", "label": "Senha (PIN) do aparelho", "field_type": "text",
                     "required": True, "placeholder": "Vai na etiqueta da caixa"},
                ],
                "rules": [],
            },
            *shipping_phases("O aparelho celular", [
                sgtc_link,
                task("planilha_imei", "IMEI na planilha de IMEIs e no controle de saída de estoque",
                     "SharePoint › Sapore › Atendimento › 11 – Controle de inventário."),
                term,
            ]),
        ],
    }

    modem = {
        "expected_asset_roles": ["Principal"],
        "required_asset_types": [modem_type, sim_type],
        "allowed_asset_types": [modem_type, sim_type],
        "require_item_recipients": True,
        "phases": [
            person_phase(
                [task("aprovacao_anexada", "Pedido e aprovação no chamado (Qualitor)")],
                [{"key": "modelo_modem", "label": "Modelo do modem", "field_type": "select", "required": True,
                  "options": ["Vivo Box", "Claro Box ZTE MF293N", "FWA Vivo Huawei"]}],
                "Confirme quem fica com o roteador e o CR que está pedindo no chamado.",
            ),
            {
                "id": "cadastrando",
                "title": "Cadastrando",
                "description": "Planilhas e SGTC antes de configurar.",
                "help_text": "Primeiro passo: preencher/cadastrar os ativos nas planilhas e no SGTC.",
                "requires_items": True,
                "tasks": [
                    task("planilha_box", "Preencher a planilha de controle Vivo BOX e linhas móveis"),
                    task("sgtc_usuario", "SGTC: verificar se o usuário está cadastrado"),
                    task("sgtc_roteador", "SGTC: cadastrar o roteador (se ainda não estiver)",
                         "Modelo; tipo Roteador; data de aquisição da nota enviada pela Dani; modalidade Comodato; "
                         "valor conforme a nota fiscal; unidade = CR do chamado; nº de série = IMEI do roteador."),
                    task("sgtc_vinculo", "SGTC: criar o vínculo com o usuário",
                         "Usuário = responsável pelo roteador; telefone = número da linha; aparelho = pesquise pelo "
                         "IMEI; observação = Chamado (nº); centro de custo = CR do lugar."),
                    task("linha_desbloqueada", "Linha de Box sem bloqueio no MVE e no Vivo Gestão"),
                ],
                "fields": [],
                "rules": [],
            },
            {
                "id": "configurando_modem",
                "title": "Configurando modem",
                "description": "Chip no modem, rede Sapore configurada e velocidade testada.",
                "help_text": ("Vivo Box: 192.168.1.1, cabo na 1ª porta, aba WiFi com SSID \"Sapore\" + senha padrão; "
                              "em System › Connect Reset desabilite. "
                              "Claro Box ZTE MF293N: 192.168.0.1, cabo na LAN 1, login embaixo do modem (só 4 tentativas). "
                              "FWA Vivo Huawei (5G CPE 5s): chip no modem, cabo de rede direto no PC/notebook, "
                              "abra http://192.168.8.1 no Edge ou Chrome e entre com a senha de administrador. "
                              "Na tela \"Configure o nome e a senha do Wi-Fi\": deixe \"5 GHz preferencial\" ligado, "
                              "troque o nome da rede (vem algo como H153-381_40FC) para Sapore (a rede 5 GHz vira "
                              "Sapore_5G sozinha) e coloque a senha padrão, que vale para as duas redes. Clique em Avançar. "
                              "Pronto quando a tela Início mostrar VIVO com sinal 5G/4G e os dois ✓ verdes. "
                              "Senhas com o time de Telecom."),
                "tasks": [
                    task("chip_no_modem", "Colocar o chip no modem"),
                    task("acessar_modem", "Acessar a página do modem como administrador",
                         "Cabo de rede direto no PC. Vivo Box 192.168.1.1 · Claro 192.168.0.1 · FWA 192.168.8.1."),
                    task("wifi", "Rede Wi-Fi \"Sapore\" com a senha padrão",
                         "No FWA: 5 GHz preferencial ligado; a rede 5 GHz fica Sapore_5G. Depois clique em Avançar."),
                    task("conectado", "Modem conectado",
                         "FWA: tela Início com VIVO 5G/4G e os dois ✓ verdes (internet e Wi-Fi 2.4/5 GHz)."),
                    task("testar_velocidade", "Testar a velocidade"),
                    task("na_caixa", "Colocar tudo dentro da caixa"),
                ],
                "fields": [],
                "rules": [],
            },
            *shipping_phases("O Vivo Box", [
                task("termo", "SGTC: emitir o termo de responsabilidade (se exigido)", required=False),
            ]),
        ],
    }

    def chip_phase(extra_tasks, extra_fields=None):
        return {
            "id": "preparando_chip",
            "title": "Preparando chip",
            "description": "Chip virgem com a linha ativa e conferida.",
            "help_text": ("Em Aparelhos e chips: escolha o chip virgem pelo ICCID e, dentro dele, a linha. "
                          "Chip virgem fica só no estoque da Telegestão; não pode ficar chip virgem nas filiais."),
            "requires_items": True,
            "tasks": extra_tasks + [
                task("linha_desbloqueada", "Linha sem bloqueio no MVE e no Vivo Gestão"),
                task("ativar_linha", "Ativar a linha no chip pelo MVE e conferir"),
                task("planilha_chips", "Atualizar a planilha de chips (coluna SIM)"),
            ],
            "fields": extra_fields or [],
            "rules": [],
        }

    def chip_sending(extra_tasks, shipping_tip):
        return {
            "id": "preparando_envio",
            "title": "Preparando envio",
            "description": "Registre no SGTC, confirme o endereço, etiquete e entregue ao Malote.",
            "help_text": ("Endereço ainda não confirmado? Pause o chamado com a observação "
                          "\"Aguardando confirmação de endereço para envio do chip\"."),
            "show_labels": True,
            "tasks": extra_tasks + [
                task("endereco_confirmado", "Endereço e quem recebe confirmados"),
                task("etiquetas", "Colar as etiquetas", "Pacotinho do chip com a linha e o CR."),
                task("malote", "Entregue ao Malote para postagem", shipping_tip),
                task("nf_se_junto", "Se vai junto com celular ou modem: NF de simples remessa", required=False),
            ],
            "fields": [],
            "rules": [],
        }

    chip_closing = closing.format(item="O chip")
    sent = {
        "id": "enviado",
        "title": "Enviado",
        "description": "O chamado só termina aqui quando o chip chega em quem recebe.",
        "closing_text": chip_closing,
        "tasks": [
            task("registrado_qualitor", "Registrar no Qualitor a linha, o chip, o termo e a data de envio"),
            task("encerrado_qualitor", "Encerrar o chamado com o texto padrão", "Use o botão Copiar texto padrão."),
            task("recebido", "Recebido pelo responsável", "Confira no rastreio ou com a pessoa."),
        ],
        "fields": [
            {"key": "codigo_rastreio", "label": "Código de rastreio", "field_type": "text", "required": False,
             "placeholder": "Ex.: AB123456789BR"},
            {"key": "data_recebimento", "label": "Data em que chegou", "field_type": "date", "required": False},
        ],
        "rules": [{
            "id": "entrega_chip", "trigger": "on_phase_complete", "target_asset_role": "ALL",
            "action_type": "update_asset", "set_status": "em_uso", "movement_type": "Entrega",
            "movement_note": "Chip recebido pelo responsável (envio pelos Correios).",
        }],
    }

    chip_send = {
        "expected_asset_roles": ["Principal"],
        "required_asset_types": [sim_type],
        "allowed_asset_types": [sim_type],
        "require_item_recipients": True,
        "phases": [
            person_phase(
                [
                    task("chamado_garantido", "Chamado aberto no Qualitor",
                         "Pedido veio por Teams, telefone ou e-mail? Abra em nome do usuário: TI › TELEFONIA / INTERNET."),
                    task("validado", "Pedido validado",
                         "Já existe linha? Por que precisa de outra? Chip junto com celular segue a aprovação do "
                         "celular; inauguração usa o memorando; fora da regra, Laércio."),
                ],
                [
                    {"key": "uso_chip", "label": "Para que é o chip", "field_type": "select", "required": True,
                     "options": ["Celular corporativo", "Totem", "Modem"]},
                    {"key": "operadora", "label": "Operadora", "field_type": "select", "required": True,
                     "options": ["Vivo (padrão)", "Claro (só com autorização do Laércio)"]},
                    {"key": "linha_origem", "label": "Linha", "field_type": "select", "required": True,
                     "options": ["Linha de estoque (CR 1601) em chip virgem", "Usuário já tem linha: usar a atual"]},
                ],
                "Vivo é a operadora com contrato e é o padrão. Outra operadora é exceção e precisa de autorização do Laércio.",
            ),
            chip_phase([
                task("separar", "Separar a linha de estoque (CR 1601) e um chip virgem",
                     "Usuário já tem linha? Use a linha atual."),
                task("claro", "Claro: pedir o chip e aguardar a chegada",
                     "Pause o chamado com a observação \"Aguardando chegada do chip da Claro\". "
                     "Se vai com aparelho, o aparelho só sai quando o chip chegar.", required=False),
            ]),
            chip_sending([
                task("sgtc_vinculo", "SGTC: tirar a linha do ESTOQUE TI e vincular ao responsável",
                     "Com CR, nº do chamado e data."),
                task("termo", "SGTC: emitir o termo (linha e chip)",
                     "Pode enviar sem esperar a assinatura, mas acompanhe."),
            ], "Etiqueta padrão e Malote (malote.campinas@sapore.com.br)."),
            sent,
        ],
    }

    chip_swap = {
        "expected_asset_roles": ["Principal"],
        "required_asset_types": [sim_type],
        "allowed_asset_types": [sim_type],
        "require_item_recipients": True,
        "phases": [
            person_phase(
                [
                    task("fotos", "Foto do chip danificado recebida",
                         "Procure o número do chip na planilha (coluna SIM) para achar a linha."),
                ],
                [
                    {"key": "linha_danificada", "label": "Linha do chip danificado", "field_type": "text",
                     "required": True, "placeholder": "(11) 90000-0000"},
                ],
                "Peça ao solicitante o endereço completo de entrega.",
            ),
            chip_phase([
                task("chip_virgem", "Separar um chip virgem"),
            ]),
            {
                "id": "preparando_envio",
                "title": "Preparando envio",
                "description": "Envelope por SEDEX e registro no Qualitor.",
                "show_labels": True,
                "tasks": [
                    task("sgtc", "SGTC: atualizar o chip da linha"),
                    task("etiquetas", "Colar as etiquetas", "Pacotinho do chip com a linha e o CR."),
                    task("sedex", "Enviar o chip em envelope por SEDEX"),
                    task("registro_envio", "Registrar no Qualitor as informações do envio"),
                ],
                "fields": [],
                "rules": [],
            },
            {**sent, "tasks": sent["tasks"] + [
                task("descarte", "Chip antigo descartado", "O chip danificado é descartado."),
            ]},
        ],
    }

    models = [
        ("envio-chip", "Envio de chip",
         "Chip com linha para celular, totem ou modem, enviado pelos Correios.", chip_send, -8),
        ("troca-chip-danificado", "Troca de chip danificado",
         "Linha do chip danificado ativada num chip virgem e enviada por SEDEX.", chip_swap, -7),
        ("kit-aparelho-chip-envio", "Entrega de aparelho + chip",
         "Da aprovação até o celular chegar em quem recebe, com envio pelos Correios.", kit, -10),
        ("envio-modem-roteador", "Envio de modem / roteador",
         "Vivo Box, Claro Box ou FWA: cadastro, configuração e envio pelos Correios.", modem, -9),
    ]
    existing = {r["slug"] for r in conn.execute("SELECT slug FROM entity_types")}
    for slug, name, description, structure, order in models:
        if not set(structure["allowed_asset_types"]) <= existing:
            continue
        body = json.dumps(structure, ensure_ascii=False)
        if conn.execute("SELECT 1 FROM ticket_templates WHERE slug = ?", (slug,)).fetchone():
            # Chamados já abertos guardam a própria cópia do roteiro; só os novos usam esta versão.
            conn.execute("UPDATE ticket_templates SET name = ?, description = ?, structure_json = ?, updated_at = ? "
                         "WHERE slug = ?", (name, description, body, ts, slug))
        else:
            conn.execute("""
                INSERT INTO ticket_templates
                (slug, name, category, description, icon, structure_json, is_active, sort_order, created_at, updated_at)
                VALUES (?, ?, 'Telefonia & Internet', ?, 'smartphone', ?, 1, ?, ?, ?)
            """, (slug, name, description, body, order, ts, ts))
    conn.execute("INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, 'true', ?)", (marker, ts))


def _install_asset_flows(conn: sqlite3.Connection) -> None:
    """Gestão de itens que já estão com alguém (Manual Sapore 4.2, 5.1, 5.2 e 5.3):
    transferência, devolução, perda/roubo/furto, danificado e desligamento.
    Estes roteiros usam "asset_source": "holder" (itens com pessoa, não do estoque)."""
    marker = "fluxos_gestao_ativos_v1"
    if conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (marker,)).fetchone():
        return
    ts = now_iso()
    types = ("celular-corporativo", "chip-sim-linha", "modem-roteador")

    # Situações novas nos tipos de item
    extra_statuses = [
        {"key": "pendente_recolhimento", "label": "Pendente de recolhimento", "color": "purple", "is_default": False},
        {"key": "danificado", "label": "Quebrado / Danificado", "color": "amber", "is_default": False},
        {"key": "perdido_roubado", "label": "Perdido / Roubado", "color": "rose", "is_default": False},
    ]
    for slug in types:
        row = conn.execute("SELECT statuses_schema FROM entity_types WHERE slug = ?", (slug,)).fetchone()
        if not row:
            continue
        statuses = json.loads(row["statuses_schema"] or "[]")
        keys = {status["key"] for status in statuses}
        statuses += [status for status in extra_statuses if status["key"] not in keys]
        conn.execute("UPDATE entity_types SET statuses_schema = ?, updated_at = ? WHERE slug = ?",
                     (json.dumps(statuses, ensure_ascii=False), ts, slug))

    def task(key, label, tip="", required=True):
        return {"id": key, "label": label, "required": required, "tip": tip}

    def person(key, label):
        return {"key": key, "label": label, "field_type": "person", "required": True}

    def rule(rule_id, status, movement, note, *, clear=False):
        item = {"id": rule_id, "trigger": "on_phase_complete", "target_asset_role": "ALL",
                "action_type": "update_asset", "set_status": status, "movement_type": movement,
                "movement_note": note}
        if clear:
            item["set_holder_from_field"] = "__CLEAR__"
        return item

    base = {"expected_asset_roles": ["Principal"], "allowed_asset_types": list(types),
            "required_asset_types": [], "asset_source": "holder"}

    transfer = {**base, "require_item_recipients": True, "phases": [
        {
            "id": "coletando_informacoes", "title": "Coletando informações",
            "description": "Quem recebe os itens e quais itens mudam de dono.",
            "help_text": ("Peça nome completo, cargo, CR, matrícula e e-mail do novo responsável e valide. "
                          "Uma linha ou aparelho tem um único usuário."),
            "requires_items": True,
            "tasks": [
                task("pedido", "Pedido no chamado (Qualitor)"),
                task("dados_novo", "Dados do novo responsável validados", "Nome completo, cargo, CR, matrícula e e-mail."),
                task("itens_conferidos", "Itens que vão mudar de dono conferidos"),
            ],
            "fields": [person("novo_responsavel", "Novo responsável")],
            "rules": [],
        },
        {
            "id": "atualizando_sistemas", "title": "Atualizando sistemas",
            "description": "SGTC, termos e Navita. Ao concluir, os itens passam para o novo responsável.",
            "tasks": [
                task("sgtc", "SGTC: remover o vínculo do antigo e vincular o novo",
                     "Com CR, nº do chamado e data nas observações."),
                task("termo_devolucao", "Termo de devolução do antigo responsável anexado"),
                task("termo_responsabilidade", "Termo de responsabilidade do novo emitido no SGTC"),
                task("navita", "Navita: renomear com o nome do novo usuário e mover para o grupo do cargo",
                     "Só para celular.", required=False),
                task("confirmado", "Confirmado no chamado (Qualitor)"),
            ],
            "fields": [],
            "rules": [rule("transferir", "em_uso", "Transferência", "Responsabilidade transferida.")],
        },
    ]}

    giveback = {**base, "phases": [
        {
            "id": "coletando_informacoes", "title": "Coletando informações",
            "description": "Quem devolve e o que volta para a sede.",
            "help_text": ("Primeiro pergunte: vai para outro colaborador ou volta à sede? "
                          "Outro colaborador: use Transferência. Sede: siga aqui."),
            "requires_items": True,
            "tasks": [
                task("destino_sede", "Confirmado que volta para a sede"),
                task("sgtc", "SGTC: desvincular e marcar Pendente de Recolhimento"),
                task("endereco_sede", "Endereço da sede informado ao usuário"),
            ],
            "fields": [person("quem_devolve", "Quem devolve")],
            "rules": [rule("aguardar", "pendente_recolhimento", "Devolução",
                           "Desvinculado; aguardando recolhimento na sede.", clear=True)],
        },
        {
            "id": "aguardando_recolhimento", "title": "Aguardando recolhimento",
            "description": "Acompanhe até o item entrar no estoque.",
            "tasks": [
                task("chegou", "Item chegou na sede"),
                task("testado", "Item testado", "Com defeito? Depois de concluir, abra \"Danificado\" na ficha do item."),
                task("termo_devolucao", "Termo de devolução anexado"),
                task("navita", "Navita: aparelho em \"Aparelho em Estoque\"", "Só para celular.", required=False),
            ],
            "fields": [],
            "rules": [rule("estoque", "disponivel", "Devolução", "Recebido e de volta ao estoque.", clear=True)],
        },
    ]}

    lost = {**base, "phases": [
        {
            "id": "coletando_informacoes", "title": "Coletando informações",
            "description": "O que aconteceu, com quem e quando.",
            "help_text": ("Reposição de aparelho por perda, roubo ou furto exige SC assinada pelo diretor + SCI "
                          "(Diretor, Gerente ou Supervisor Regional) ou e-mail do Júnior Feltrin."),
            "requires_items": True,
            "tasks": [
                task("bo", "Boletim de ocorrência anexado (roubo ou furto)", required=False),
                task("aprovacao", "Aprovação para reposição anexada (se for repor)", required=False),
            ],
            "fields": [
                person("quem_estava", "Quem estava com o item"),
                {"key": "ocorrencia", "label": "O que aconteceu", "field_type": "select", "required": True,
                 "options": ["Perda", "Roubo", "Furto"]},
                {"key": "data_ocorrencia", "label": "Data", "field_type": "date", "required": True},
                {"key": "numero_bo", "label": "Nº do B.O.", "field_type": "text", "required": False},
            ],
            "rules": [],
        },
        {
            "id": "bloqueios", "title": "Bloqueios",
            "description": "Proteger os dados e a linha. Ao concluir, o item fica Perdido / Roubado.",
            "tasks": [
                task("navita", "Navita: bloquear o aparelho", "Só para celular.", required=False),
                task("linha", "Vivo Gestão: bloquear a linha", "A linha pode voltar num chip virgem (Troca de chip)."),
                task("sgtc", "SGTC: remover o vínculo e marcar Perdido / Roubado"),
                task("avisado", "Usuário e gestor avisados"),
                task("reposicao", "Precisa repor? Abrir \"Entrega de aparelho + chip\" com motivo Perda, roubo ou furto",
                     required=False),
            ],
            "fields": [],
            "rules": [rule("perdido", "perdido_roubado", "Baixa", "Perda, roubo ou furto registrado.", clear=True)],
        },
    ]}

    damaged = {**base, "phases": [
        {
            "id": "coletando_informacoes", "title": "Coletando informações",
            "description": "Celular quebrado é incidente: nada de guardar no armário para ver depois.",
            "help_text": "Confirme nome completo e CR de quem entrega o aparelho e peça a abertura de chamado.",
            "requires_items": True,
            "tasks": [task("chamado", "Chamado aberto no Qualitor")],
            "fields": [person("quem_entrega", "Quem entrega o aparelho")],
            "rules": [],
        },
        {
            "id": "avaliacao", "title": "Avaliação",
            "description": "Teste, garantia e registro da avaria. Ao concluir, o item fica Quebrado / Danificado.",
            "help_text": ("Mau uso na região de Campinas: oriente levar à autorizada Samsung mais próxima e acompanhe. "
                          "A cobrança do conserto é definida depois do orçamento."),
            "tasks": [
                task("teste", "Testar o aparelho e verificar mau uso"),
                task("garantia", "Conferir a garantia pela NF no SGTC"),
                task("fotos", "Fotografar a avaria e anexar no SGTC"),
                task("sgtc_status", "SGTC: status Quebrado / Danificado"),
                task("planilha", "Registrar na planilha de avarias",
                     "Equipamento, usuário, CR, data, IMEI, marca e modelo."),
                task("email", "E-mail aos envolvidos"),
                task("separado", "Separado para orçamento ou conserto"),
            ],
            "fields": [{"key": "diagnostico", "label": "Diagnóstico", "field_type": "select", "required": True,
                        "options": ["Defeito (garantia)", "Mau uso", "Sem defeito"]}],
            "rules": [rule("avaria", "danificado", "Manutenção", "Avaria registrada.", clear=True)],
        },
    ]}

    dismissal = {**base, "phases": [
        {
            "id": "coletando_informacoes", "title": "Coletando informações",
            "description": "Destino dos itens de quem foi desligado.",
            "help_text": ("Pergunte ao gestor o destino do aparelho e oriente-o a abrir chamado com os dados do novo "
                          "responsável e o CR de destino. Se vai para outro colaborador, use Transferência."),
            "requires_items": True,
            "tasks": [task("gestor", "Destino confirmado com o gestor")],
            "fields": [person("desligado", "Colaborador desligado")],
            "rules": [],
        },
        {
            "id": "bloqueios", "title": "Bloqueios",
            "description": "Ao concluir, os itens ficam Pendente de recolhimento.",
            "tasks": [
                task("navita", "Navita: bloquear o aparelho", required=False),
                task("linha", "Vivo Gestão: bloquear a linha e mudar o CR da linha para 1601"),
                task("sgtc", "SGTC: desvincular o aparelho e mudar o status para Estoque"),
            ],
            "fields": [],
            "rules": [rule("desvincular", "pendente_recolhimento", "Devolução",
                           "Desligamento: desvinculado, aguardando recolhimento.", clear=True)],
        },
        {
            "id": "aguardando_recolhimento", "title": "Aguardando recolhimento",
            "tasks": [task("chegou", "Itens chegaram na sede"), task("testado", "Itens testados")],
            "fields": [],
            "rules": [rule("estoque", "disponivel", "Devolução", "Recebido e de volta ao estoque.", clear=True)],
        },
    ]}

    flows = [
        ("transferencia-ativo", "Transferência para outro colaborador", "O item muda de dono: SGTC, termos e Navita.", transfer),
        ("devolucao-ativo", "Devolução para a sede", "Desvincula, aguarda o recolhimento e volta ao estoque.", giveback),
        ("perda-roubo-ativo", "Perda, roubo ou furto", "Bloqueios de aparelho e linha e baixa do item.", lost),
        ("danificado-ativo", "Aparelho danificado", "Teste, garantia, fotos e planilha de avarias.", damaged),
        ("desligamento-colaborador", "Desligamento de colaborador", "Bloqueios e recolhimento dos itens.", dismissal),
    ]
    for order, (slug, name, description, structure) in enumerate(flows, start=10):
        body = json.dumps(structure, ensure_ascii=False)
        if conn.execute("SELECT 1 FROM ticket_templates WHERE slug = ?", (slug,)).fetchone():
            conn.execute("UPDATE ticket_templates SET name = ?, description = ?, structure_json = ?, updated_at = ? "
                         "WHERE slug = ?", (name, description, body, ts, slug))
        else:
            conn.execute("""
                INSERT INTO ticket_templates
                (slug, name, category, description, icon, structure_json, is_active, sort_order, created_at, updated_at)
                VALUES (?, ?, 'Gestão de itens', ?, 'arrows', ?, 1, ?, ?, ?)
            """, (slug, name, description, body, order, ts, ts))
    conn.execute("INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, 'true', ?)", (marker, ts))
