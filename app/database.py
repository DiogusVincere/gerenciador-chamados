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
    """Roteiro real da equipe: entrega de aparelho + chip com envio pelos Correios.
    Cada etapa é também a situação do chamado: Coletando informações > Preparando ativos >
    Preparando envio > Enviado. Só termina quando o kit chega na pessoa."""
    marker = "kit_shipping_model_v1"
    if conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (marker,)).fetchone():
        return
    ts = now_iso()
    phone_type, sim_type = "celular-corporativo", "chip-sim-linha"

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

    existing = {r["slug"] for r in conn.execute("SELECT slug FROM entity_types")}
    if {phone_type, sim_type} <= existing:
        def task(key, label, tip=""):
            return {"id": key, "label": label, "required": True, "tip": tip}

        structure = {
            "expected_asset_roles": ["Principal"],
            "required_asset_types": [phone_type, sim_type],
            "allowed_asset_types": [phone_type, sim_type],
            "require_item_recipients": True,
            "phases": [
                {
                    "id": "coletando_informacoes",
                    "title": "Coletando informações",
                    "description": "Confira a aprovação e os dados de quem vai receber o kit.",
                    "help_text": ("Só siga com a S.C.I anexada no chamado, assinada e aprovada pela diretoria da "
                                  "regional da localidade da pessoa ou pelo Júnior Feltrin. Vale aprovação por e-mail."),
                    "tasks": [
                        task("sci_anexada", "S.C.I anexada no chamado e assinada"),
                        task("aprovacao_conferida", "Aprovação conferida",
                             "Diretoria da regional da pessoa ou Júnior Feltrin. Pode ser por e-mail."),
                        task("dados_confirmados", "Dados confirmados com o solicitante",
                             "Nome completo, e-mail, CR, matrícula e endereço para entrega."),
                    ],
                    "fields": [
                        {"key": "aprovado_por", "label": "Quem aprovou", "field_type": "select", "required": True,
                         "options": ["Diretoria da regional", "Júnior Feltrin"]},
                        {"key": "forma_aprovacao", "label": "Como foi aprovado", "field_type": "select", "required": True,
                         "options": ["S.C.I assinada", "E-mail"]},
                        {"key": "responsavel_kit", "label": "Responsável pelo kit (quem recebe)",
                         "field_type": "person", "required": True},
                    ],
                    "rules": [],
                },
                {
                    "id": "preparando_ativos",
                    "title": "Preparando ativos",
                    "description": "Separe o aparelho, a linha e um chip virgem e deixe tudo configurado.",
                    "help_text": ("Em Aparelhos e chips: adicione o aparelho pelo Nº ou pelo IMEI, escolha o chip "
                                  "virgem pelo ICCID e, dentro do chip, a linha."),
                    "requires_items": True,
                    "tasks": [
                        task("escolher_aparelho", "Escolher o aparelho", "Procure pelo Nº do aparelho (ex.: 93) ou pelo IMEI."),
                        task("escolher_linha_chip", "Escolher a linha e um chip virgem"),
                        task("vincular_operadora", "Vincular a linha ao ICCID no sistema da operadora",
                             "O passo a passo desse sistema será adicionado aqui."),
                        task("configurar_aparelho", "Configurar o aparelho conforme o passo a passo",
                             "O passo a passo de configuração será adicionado aqui."),
                        task("chip_no_aparelho", "Colocar o chip com a linha no aparelho"),
                    ],
                    "fields": [
                        {"key": "senha_aparelho", "label": "Senha do aparelho", "field_type": "text", "required": True,
                         "placeholder": "Vai na etiqueta da caixa"},
                    ],
                    "rules": [],
                },
                {
                    "id": "preparando_envio",
                    "title": "Preparando envio",
                    "description": "Etiquete, registre no SGTC, empacote e poste.",
                    "help_text": "O envelope do chip vai junto no kit, mesmo com o chip já dentro do aparelho.",
                    "show_labels": True,
                    "tasks": [
                        task("etiqueta_envelope", "Etiquetar o envelope do chip (linha e CR)"),
                        task("etiqueta_caixa", "Etiquetar a caixa com a senha do aparelho"),
                        task("etiqueta_kit", "Etiqueta do kit: responsável, linha, CR e nº do chamado"),
                        task("vincular_sgtc", "Vincular tudo no SGTC"),
                        task("empacotar", "Empacotar devidamente"),
                        task("nota_transferencia", "Fazer a nota de transferência"),
                        task("postar_pac", "Postar nos Correios via PAC"),
                    ],
                    "fields": [
                        {"key": "nota_transferencia", "label": "Nº da nota de transferência", "field_type": "text",
                         "required": True},
                        {"key": "codigo_rastreio", "label": "Código de rastreio", "field_type": "text",
                         "required": True, "placeholder": "Ex.: AB123456789BR"},
                    ],
                    "rules": [],
                },
                {
                    "id": "enviado",
                    "title": "Enviado",
                    "description": "Acompanhe o rastreio. O chamado só termina quando o kit chega na pessoa.",
                    "tasks": [task("kit_recebido", "Kit recebido pelo responsável",
                                   "Confira no rastreio ou com a pessoa.")],
                    "fields": [{"key": "data_recebimento", "label": "Data em que chegou", "field_type": "date",
                                "required": False}],
                    "rules": [{
                        "id": "entrega_kit_envio", "trigger": "on_phase_complete", "target_asset_role": "ALL",
                        "action_type": "update_asset", "set_status": "em_uso", "movement_type": "Entrega",
                        "movement_note": "Kit recebido pelo responsável (envio pelos Correios).",
                    }],
                },
            ],
        }
        conn.execute("""
            INSERT INTO ticket_templates
            (slug, name, category, description, icon, structure_json, is_active, sort_order, created_at, updated_at)
            VALUES ('kit-aparelho-chip-envio', ?, 'Telefonia & Internet', ?, 'smartphone', ?, 1, -10, ?, ?)
            ON CONFLICT(slug) DO NOTHING
        """, ("Entrega de aparelho + chip", "Da S.C.I aprovada até o kit chegar na pessoa, com envio pelos Correios.",
              json.dumps(structure, ensure_ascii=False), ts, ts))
    conn.execute("INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, 'true', ?)", (marker, ts))
