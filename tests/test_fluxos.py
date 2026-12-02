import asyncio
import base64
import io
import json
import os
import sqlite3
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from unittest.mock import patch
from zipfile import ZipFile

from openpyxl import load_workbook

from app import config_loader, database
from app.main import app
from app.modules.armazenamento import service as storage
from app.modules.ativos import service as inventory
from app.modules.chamados import service as tickets
from app.modules.configuracao import service as settings
from app.modules.modelos_chamado import service as models


async def request(method, path, *, query=None, form=None, host="127.0.0.1", headers=None):
    messages = []
    raw_headers = [(key.encode(), value.encode()) for key, value in (headers or {}).items()]
    body = urlencode(form or {}, doseq=True).encode()
    if form is not None:
        raw_headers.append((b"content-type", b"application/x-www-form-urlencoded"))
    scope = {
        "type": "http", "method": method, "scheme": "http", "path": path, "root_path": "",
        "headers": raw_headers, "query_string": urlencode(query or {}).encode(),
        "server": ("localhost", 8000), "client": (host, 1),
    }

    body_received = False

    async def receive():
        nonlocal body_received
        if body_received:
            await asyncio.Future()
        body_received = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    return messages[0]["status"], dict(messages[0]["headers"]), b"".join(
        message.get("body", b"") for message in messages
    )


class OperationalFlowsTest(unittest.TestCase):
    def setUp(self):
        context = ExitStack()
        self.addCleanup(context.close)
        directory = context.enter_context(TemporaryDirectory())
        self.root = Path(directory)
        context.enter_context(patch.object(config_loader, "CONFIG_FILE", self.root / "config.json"))
        context.enter_context(patch.dict(os.environ, {"SUPORTE_TI_PASSWORD": ""}))
        self.dirs = config_loader.ensure_data_directories(self.root / "dados")
        config_loader.save_config({"data_dir": str(self.dirs["data_dir"])})
        database.init_db()
        self.cr = settings.create_hierarchy_node("Centros de Custo (CR)", "CEPACOL", "0509")
        self.templates = {model["slug"]: model["id"] for model in models.list_ticket_templates()}

    def phone(self, code="012345678901234"):
        return inventory.create_assets(1, [code], "Celular", self.cr, "", {}, "Teste")[0]

    def sim(self):
        return inventory.create_assets(
            2, ["89550000000000000001"], "Chip", self.cr, "", {"operadora": "Vivo"}, "Teste",
        )[0]

    def delivery(self, *, model="entrega-so-aparelho", assets=None):
        return tickets.create_ticket(
            self.templates[model], "EXTERNO", "", "Pessoa (0001)", self.cr, "", "Teste",
            [{"asset_id": asset, "asset_role": "Principal"} for asset in assets or []],
        )

    def finish(self, ticket, index):
        phase = tickets.get_ticket(ticket)["state"]["phases"][index]
        values = {
            field["key"]: str(self.cr) if field["field_type"] == "hierarchy_select" else "Pessoa (0001)"
            for field in phase["fields"]
        }
        return tickets.complete_phase_and_advance(
            ticket, index, [task["id"] for task in phase["tasks"]], values, "", "Teste",
        )

    def test_edit_inventory_and_archive_preserve_history(self):
        first = self.phone()
        second = self.phone("023456789012345")
        fields = {"imei_1": "012345678901234", "marca_modelo": "Celular"}
        with self.assertRaises(ValueError):
            inventory.update_asset(second, "023456789012345", "Celular", self.cr, "", fields)
        fields["imei_1"] = "abc"
        with self.assertRaises(ValueError):
            inventory.update_asset(second, "023456789012345", "Celular", self.cr, "", fields)
        status, _, _ = asyncio.run(request("POST", f"/ativos/{first}/excluir", form={}))
        self.assertEqual(status, 303)
        item = inventory.get_asset(first)
        self.assertEqual(item["status_key"], "baixado")
        self.assertEqual({movement["movement_type"] for movement in item["movements"]}, {"Criacao", "Baixa"})

    def test_delivery_requires_matching_assets_and_protects_finished_checklist(self):
        phone, sim = self.phone(), self.sim()
        with self.assertRaises(ValueError):
            self.delivery(assets=[sim])
        ticket = self.delivery()
        self.assertFalse(self.finish(ticket, 0)["ok"])
        tickets.link_asset_to_ticket(ticket, phone, "Aparelho Celular", "Teste")
        self.assertTrue(self.finish(ticket, 0)["ok"])
        self.assertEqual(inventory.get_asset(phone)["current_holder"], "Pessoa (0001)")
        with self.assertRaises(ValueError):
            tickets.toggle_task_in_ticket(ticket, 0, "conferir_1", False, "Teste")
        with self.assertRaises(ValueError):
            tickets.unlink_asset_from_ticket(ticket, phone, "Teste")
        inventory.register_movement(phone, "Devolucao", "em_uso", "Pessoa (0001)", self.cr, "Teste", "")
        self.assertIn(phone, [asset["id"] for asset in inventory.list_assets(stock_only=True)["items"]])
        sim_delivery = self.delivery(model="entrega-so-chip", assets=[sim])
        self.assertTrue(self.finish(sim_delivery, 0)["ok"])

    def test_kit_checks_both_types_and_search_finds_old_stock(self):
        oldest = self.phone()
        codes = [str(100000000000000 + i) for i in range(205)]
        inventory.create_assets(1, codes, "Lote", self.cr, "", {}, "Teste", batch=True)
        code = inventory.get_asset(oldest)["tag_code"]
        status, _, body = asyncio.run(request("GET", "/chamados/novo", query={
            "template_id": self.templates["entrega-so-aparelho"], "asset_q": code,
        }))
        self.assertEqual(status, 200)
        self.assertIn(code.encode(), body)
        kit = self.delivery(model="entrega-celular-e-chip", assets=[oldest])
        phases = len(tickets.get_ticket(kit)["state"]["phases"])
        for phase in range(phases - 1):
            self.assertTrue(self.finish(kit, phase)["ok"])
        self.assertFalse(self.finish(kit, phases - 1)["ok"])
        tickets.link_asset_to_ticket(kit, self.sim(), "Chip SIM", "Teste")
        self.assertTrue(self.finish(kit, phases - 1)["ok"])

    def test_reopening_and_manual_movements_respect_reservations(self):
        phone = self.phone()
        first = self.delivery(assets=[phone])
        with self.assertRaises(ValueError):
            inventory.register_movement(phone, "Entrega", "em_uso", "Pessoa", self.cr, "Teste", "")
        tickets.update_ticket_status_and_notes(first, "cancelado", "", "Teste")
        self.delivery(assets=[phone])
        with self.assertRaises(ValueError):
            tickets.update_ticket_status_and_notes(first, "em_andamento", "", "Teste")
        self.assertEqual(tickets.get_ticket(first)["status"], "cancelado")

    def test_user_rename_preserves_assets_and_history(self):
        inventory.create_user("Nome Inicial", "0001", self.cr)
        phone = self.phone()
        inventory.register_movement(phone, "Entrega", "em_uso", "Nome Inicial (0001)", self.cr, "Teste", "")
        with self.assertRaises(ValueError):
            settings.delete_hierarchy_node(self.cr)
        newer_cr = settings.create_hierarchy_node("Centros de Custo (CR)", "Outro", "0510")
        inventory.update_user("Nome Corrigido", "0001", newer_cr)
        user, = inventory.list_users()
        self.assertEqual(user["cr_code"], "0510")
        links = inventory.list_user_links(user["holder"], user["previous_holders"])
        self.assertEqual(links["assets"][0]["id"], phone)
        self.assertEqual(links["movements"][0]["to_holder"], "Nome Inicial (0001)")

    def test_backup_restore_and_exports(self):
        phone = self.phone()
        data = b"%PDF-teste"
        (self.dirs["anexos_dir"] / "termo.pdf").write_bytes(data)
        inventory.add_attachment(phone, "termo.pdf", "termo.pdf", "application/pdf", len(data), "", "Teste")
        backup = storage.create_backup()
        extracted = self.root / "restaurado"
        with ZipFile(backup["path"]) as bundle:
            self.assertIsNone(bundle.testzip())
            self.assertEqual(set(bundle.namelist()), {"sistema.db", "anexos/termo.pdf"})
            bundle.extractall(extracted)
        self.assertEqual((extracted / "anexos" / "termo.pdf").read_bytes(), data)
        with closing(sqlite3.connect(extracted / "sistema.db")) as restored:
            self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(restored.execute("SELECT stored_filename FROM attachments").fetchone()[0], "termo.pdf")
        with patch.object(config_loader, "CONFIG_FILE", self.root / "restore-config.json"):
            config_loader.save_config({"data_dir": str(extracted)})
            self.assertEqual(asyncio.run(request("GET", f"/ativos/{phone}"))[0], 200)
            attachment_id = inventory.get_asset(phone)["attachments"][0]["id"]
            status, _, body = asyncio.run(request("GET", f"/ativos/{phone}/anexos/{attachment_id}/ver"))
            self.assertEqual((status, body), (200, data))
        self.assertIn(b",0509,CEPACOL", storage.export_table_csv("assets"))
        workbook = load_workbook(io.BytesIO(storage.export_assets_xlsx()), read_only=True)
        try:
            self.assertIn("0509", tuple(workbook.active.values)[1])
        finally:
            workbook.close()

    def test_import_rejects_malformed_task_and_accepts_export(self):
        payload = {"ticket_templates": [{
            "slug": "teste", "name": "Teste", "structure": {"phases": [{"id": "p", "tasks": [123]}]},
        }]}
        with self.assertRaises(ValueError):
            storage.import_layouts(json.dumps(payload).encode())
        self.assertNotIn("teste", {item["slug"] for item in models.list_ticket_templates()})
        result = storage.import_layouts(storage.export_layouts()["content"])
        self.assertEqual(result["template_count"], len(self.templates))

    def test_main_pages_render_and_ticket_can_start_with_several_items(self):
        self.assertEqual(asyncio.run(request("GET", "/"))[0], 303)
        self.assertEqual(asyncio.run(request("GET", "/chamados/novo", query={
            "template_id": self.templates["entrega-so-aparelho"]}))[0], 200)
        for path in ("/ativos", "/ativos/novo", "/ativos/usuarios", "/chamados",
                     "/chamados/novo", "/modelos", "/modelos/1", "/configuracao", "/armazenamento"):
            with self.subTest(path=path):
                self.assertEqual(asyncio.run(request("GET", path))[0], 200)
        first = self.phone()
        second = self.phone("023456789012345")
        status, headers, _ = asyncio.run(request("POST", "/chamados/novo", form={
            "template_id": self.templates["entrega-so-aparelho"], "external_ref": "LOTE",
            "initial_asset_id": [first, second], "initial_asset_role": ["Aparelho Celular"] * 2,
        }))
        self.assertEqual(status, 303)
        ticket_id = int(headers[b"location"].decode().split("?")[0].rsplit("/", 1)[-1])
        self.assertEqual({item["asset_id"] for item in tickets.get_ticket(ticket_id)["linked_assets"]}, {first, second})

    def test_quick_registration_feeds_new_and_existing_tickets(self):
        compact = {"rapido": "true"}
        user = {"name": "Pessoa do chamado", "registration": "0012", "hierarchy_id": self.cr}
        for path in ("/ativos/usuarios", "/ativos/novo"):
            status, _, body = asyncio.run(request("GET", path, query=compact))
            self.assertEqual(status, 200)
            self.assertNotIn(b"<header", body)
        status, _, body = asyncio.run(request("POST", "/ativos/usuarios", query=compact, form=user))
        self.assertEqual(status, 200)
        self.assertIn(b"Pessoa do chamado (0012)", body)
        status, _, body = asyncio.run(request("POST", "/chamados/cadastro-linha", form={"number": "+55 (11) 91234-5678"}))
        self.assertEqual(status, 200)
        self.assertIn(b"11912345678", body)
        tickets.register_phone_line("(11) 91234-5678")
        self.assertEqual(tickets.list_phone_lines(), ["11912345678"])
        status, _, body = asyncio.run(request("POST", "/ativos/novo", query=compact, form={
            "type_id": 1, "fixed_tag_code": "012345678901234", "fixed_display_name": "Aparelho",
        }))
        self.assertEqual(status, 200)
        self.assertIn(b"celular-corporativo", body)
        asset = inventory.list_assets(stock_only=True)["items"][0]
        status, headers, _ = asyncio.run(request("POST", "/chamados/novo", form={
            "template_id": self.templates["entrega-so-aparelho"], "external_ref": "QUICK",
            "initial_asset_id": asset["id"], "recipient_registration": "0012", "line_number": "11912345678",
        }))
        self.assertEqual(status, 303)
        ticket_id = int(headers[b"location"].decode().split("?")[0].rsplit("/", 1)[-1])
        item = tickets.get_ticket(ticket_id)
        self.assertEqual(item["state"]["line_number"], "11912345678")
        self.assertEqual(item["requester_name"], "Pessoa do chamado (0012)")
        self.assertEqual(item["hierarchy_id"], self.cr)
        self.assertEqual(item["linked_assets"][0]["asset_id"], asset["id"])
        tickets.register_phone_line("1182345678")
        status, _, _ = asyncio.run(request("POST", f"/chamados/{ticket_id}/contatos", form={
            "line_number": "1182345678",
        }))
        self.assertEqual(status, 200)
        self.assertEqual(tickets.get_ticket(ticket_id)["state"]["line_number"], "1182345678")
        status, _, _ = asyncio.run(request("POST", f"/chamados/{ticket_id}/contatos", form={"line_number": "123"}))
        self.assertEqual(status, 422)
        self.assertEqual(tickets.get_ticket(ticket_id)["state"]["line_number"], "1182345678")

    def test_opening_keeps_submitted_details_after_stock_validation_fails(self):
        sim = self.sim()
        status, _, body = asyncio.run(request("POST", "/chamados/novo", form={
            "template_id": self.templates["entrega-so-aparelho"], "external_ref": "CH-RASCUNHO",
            "initial_asset_id": sim, "notes": "Observacao preservada", "initial_asset_role": "Principal",
        }))
        self.assertEqual(status, 422)
        self.assertIn(b'value="CH-RASCUNHO"', body)
        self.assertIn(b"err", body.lower())

    def test_failed_completion_and_pause_preserve_draft(self):
        ticket = self.delivery()
        phase_url = f"/chamados/{ticket}/fases/0/processar"
        form = {"checked_tasks": "conferir_1", "phase_notes": "Rascunho da etapa",
                "field__usuario_recebedor": "Pessoa (0001)", "field__setor_destino_id": str(self.cr)}
        status, headers, _ = asyncio.run(request("POST", phase_url, form=dict(form, action_mode="complete_phase")))
        self.assertEqual(status, 303)
        self.assertIn(b"err=", headers[b"location"])
        item = tickets.get_ticket(ticket)
        phase = item["state"]["phases"][0]
        self.assertEqual(item["status"], "em_andamento")
        self.assertEqual(phase["phase_notes"], "Rascunho da etapa")
        self.assertEqual(phase["field_values"]["usuario_recebedor"], "Pessoa (0001)")
        self.assertTrue(phase["tasks"][0]["done"])

        status, _, _ = asyncio.run(request("POST", phase_url, form=dict(form, action_mode="pause", phase_notes="Pausa salva")))
        self.assertEqual(status, 303)
        self.assertEqual(tickets.get_ticket(ticket)["state"]["phases"][0]["phase_notes"], "Pausa salva")
        _, _, body = asyncio.run(request("GET", f"/chamados/{ticket}"))
        self.assertIn(b"Retomar atendimento", body)
        self.assertNotIn(b'data-checklist-url=', body)
        self.assertFalse(self.finish(ticket, 0)["ok"])
        tickets.update_ticket_status_and_notes(ticket, "em_andamento", "", "Teste")
        _, _, body = asyncio.run(request("GET", f"/chamados/{ticket}"))
        self.assertIn(b"Passo 1 de", body)
        self.assertIn(b"Celular Corporativo", body)

    def test_model_builder_from_blank_draft_to_delivery(self):
        def post(path, **form):
            code, headers, _ = asyncio.run(request("POST", path, form=form))
            self.assertEqual(code, 303)
            return headers[b"location"].decode()

        created = post("/modelos/novo", name="Meu roteiro de entrega", draft="true")
        model_id = int(created.split("?")[0].rsplit("/", 1)[-1])
        url = f"/modelos/{model_id}"
        draft = models.get_ticket_template(model_id)
        self.assertEqual(draft["structure"]["phases"], [])
        self.assertFalse(draft["is_active"])
        self.assertIn("err=", post(f"{url}/disponibilidade", ativo="true"))
        _, _, body = asyncio.run(request("GET", "/chamados/novo"))
        self.assertNotIn(b"Meu roteiro de entrega", body)

        post(f"{url}/fases/salvar", title="Conferir e entregar")
        phase = models.get_ticket_template(model_id)["structure"]["phases"][0]
        path = f"{url}/fases/{phase['id']}"
        post(f"{path}/tarefas/salvar", label="Conferir os 15 digitos", required="1", tip="Veja a etiqueta.")
        post(f"{path}/campos/salvar", label="Resultado da vistoria", field_type="select",
             required="1", options_raw="Certo\nCom avaria")
        post(f"{path}/regras/salvar", preset="delivery", set_status="em_uso")
        phase = models.get_ticket_template(model_id)["structure"]["phases"][0]
        self.assertEqual(phase["fields"][0]["options"], ["Certo", "Com avaria"])
        rule = phase["rules"][0]
        self.assertEqual(rule["movement_type"], "Entrega")
        questions = {field["label"]: field for field in phase["fields"]}
        self.assertEqual(rule["set_holder_from_field"], questions["Quem recebe?"]["key"])
        location = questions["CR de destino"]
        self.assertEqual(rule["set_hierarchy_from_field"], location["key"])
        self.assertIn("err=", post(f"{path}/campos/{location['key']}/excluir"))
        self.assertIn("msg=", post(f"{path}/regras/salvar", rule_id=rule["id"], preset="custom",
                                  set_status="em_uso", movement_type="Entrega",
                                  set_holder_from_field=rule["set_holder_from_field"],
                                  set_hierarchy_from_field=location["key"], movement_note="Com termo"))

        _, _, body = asyncio.run(request("GET", url, query={"phase_id": phase["id"]}))
        self.assertIn(b'id="model-preview"', body)
        self.assertIn(b"Certo", body)
        self.assertIn(b"0509 - CEPACOL", body)
        post(f"{url}/disponibilidade", ativo="true")
        _, _, body = asyncio.run(request("GET", "/chamados/novo", query={"template_id": model_id}))
        self.assertIn(b"Meu roteiro de entrega", body)
        phone = self.phone()
        ticket_id = tickets.create_ticket(model_id, "CH-MODELO", "", "", self.cr, "", "Teste", [{"asset_id": phone}])
        result = tickets.complete_phase_and_advance(
            ticket_id, 0, [phase["tasks"][0]["id"]], {
                questions["Resultado da vistoria"]["key"]: "Certo",
                rule["set_holder_from_field"]: "Pessoa (0001)",
                location["key"]: str(self.cr),
            }, "", "Teste",
        )
        self.assertTrue(result["ok"])
        self.assertEqual(inventory.get_asset(phone)["current_holder"], "Pessoa (0001)")
        copied = post(f"{url}/duplicar", draft="true")
        copy_id = int(copied.split("?")[0].rsplit("/", 1)[-1])
        self.assertFalse(models.get_ticket_template(copy_id)["is_active"])

    def test_kit_shipping_flow_from_approval_to_arrival(self):
        inventory.create_user("Maria Souza", "0444", self.cr, address="Rua A, 10 - Centro, Campinas - SP")
        phone, chip = self.phone(), self.sim()
        ticket = tickets.create_ticket(self.templates["kit-aparelho-chip-envio"], "5501", "", "Gestor", None, "", "Teste", [])
        state = tickets.get_ticket(ticket)["state"]
        self.assertEqual([p["title"] for p in state["phases"]],
                         ["Coletando informações", "Configurando ativos", "Preparando envio", "Enviado"])

        def done(index, values):
            phase = tickets.get_ticket(ticket)["state"]["phases"][index]
            return tickets.complete_phase_and_advance(ticket, index, [t["id"] for t in phase["tasks"]], values, "", "Teste")

        # 1. Coletando informações: não sai enquanto o cadastro de quem recebe estiver incompleto
        first = {"motivo": "Novo aparelho para colaborador", "aprovacao": "E-mail do Júnior Feltrin",
                 "responsavel_kit": "0444"}
        result = done(0, first)
        self.assertFalse(result["ok"])
        self.assertIn("cargo, e-mail", result["errors"][0])
        inventory.update_user("Maria Souza", "0444", self.cr, email="maria@empresa.com.br", role="Gerente")
        self.assertTrue(done(0, first)["ok"])
        self.assertEqual(tickets.get_ticket(ticket)["kit_person"]["role"], "Gerente")

        # 2. Configurando ativos: sem itens não avança
        self.assertFalse(done(1, {"senha_aparelho": "4321"})["ok"])
        tickets.link_asset_to_ticket(ticket, phone, "Principal", "Teste")
        tickets.pair_chip_with_device(ticket, phone, chip, "Teste")
        line = tickets.register_phone_line("(19) 98888-0001")
        tickets.set_item_recipient(ticket, chip, "", "Teste", item_line=line)
        self.assertTrue(done(1, {"senha_aparelho": "4321"})["ok"])

        # 3. Preparando envio: etiquetas prontas
        _, _, labels = asyncio.run(request("GET", f"/chamados/{ticket}/etiquetas"))
        for text in ("(19) 98888-0001", "4321", "Maria Souza", "#5501", "0509", "Rua A, 10"):
            self.assertIn(text.encode(), labels)
        self.assertTrue(done(2, {"nf_simples_remessa": "NF-77"})["ok"])

        # 4. Enviado: texto padrão e rastreio; só conclui quando chega
        tickets.save_phase_details(ticket, 3, {"codigo_rastreio": "AB123456789BR"}, "")
        _, _, body = asyncio.run(request("GET", f"/chamados/{ticket}"))
        self.assertIn(b"AB123456789BR", body)
        self.assertIn("aguardar o prazo de 48 horas".encode(), body)
        self.assertEqual(inventory.get_asset(phone)["current_holder"], "")
        self.assertTrue(done(3, {"codigo_rastreio": "AB123456789BR"})["ok"])
        self.assertEqual(tickets.get_ticket(ticket)["status"], "concluido")
        self.assertEqual(inventory.get_asset(phone)["current_holder"], "Maria Souza (0444)")
        self.assertEqual(inventory.get_asset(chip)["custom_data"]["numero_linha"], line)

    def test_modem_shipping_model_is_installed(self):
        state = tickets.create_ticket(self.templates["envio-modem-roteador"], "M1", "", "", None, "", "Teste", [])
        phases = tickets.get_ticket(state)["state"]["phases"]
        self.assertEqual([p["title"] for p in phases],
                         ["Coletando informações", "Cadastrando", "Configurando modem", "Preparando envio", "Enviado"])
        self.assertNotIn("Sapore@", json.dumps(phases, ensure_ascii=False))
        fwa = phases[2]["help_text"]
        self.assertIn("5 GHz preferencial", fwa)
        self.assertIn("Sapore_5G", fwa)
        for slug in ("envio-chip", "troca-chip-danificado", "kit-aparelho-chip-envio"):
            self.assertNotIn("Sapore@", json.dumps(models.get_ticket_template(self.templates[slug]), ensure_ascii=False))

    def test_chip_shipping_flow_and_damaged_chip_swap(self):
        inventory.create_user("Ana Lima", "0555", self.cr, email="ana@empresa.com.br", role="Supervisora",
                              address="Av. B, 20 - Jundiaí - SP")
        chip = self.sim()
        ticket = tickets.create_ticket(self.templates["envio-chip"], "C1", "", "", None, "", "Teste", [])
        self.assertEqual([p["title"] for p in tickets.get_ticket(ticket)["state"]["phases"]],
                         ["Coletando informações", "Preparando chip", "Preparando envio", "Enviado"])

        def done(index, values):
            phase = tickets.get_ticket(ticket)["state"]["phases"][index]
            return tickets.complete_phase_and_advance(
                ticket, index, [t["id"] for t in phase["tasks"]], values, "", "Teste")

        self.assertTrue(done(0, {"uso_chip": "Totem", "operadora": "Vivo (padrão)",
                                 "linha_origem": "Linha de estoque (CR 1601) em chip virgem",
                                 "responsavel_kit": "0555"})["ok"])
        self.assertFalse(done(1, {})["ok"])
        tickets.link_asset_to_ticket(ticket, chip, "Principal", "Teste")
        line = tickets.register_phone_line("(11) 97777-0002")
        tickets.set_item_recipient(ticket, chip, "", "Teste", item_line=line)
        self.assertTrue(done(1, {})["ok"])
        _, _, labels = asyncio.run(request("GET", f"/chamados/{ticket}/etiquetas"))
        self.assertIn(b"(11) 97777-0002", labels)
        self.assertNotIn(b"Caixa do aparelho", labels)
        self.assertTrue(done(2, {})["ok"])
        _, _, body = asyncio.run(request("GET", f"/chamados/{ticket}"))
        self.assertIn("O chip foi enviado".encode(), body)
        self.assertTrue(done(3, {})["ok"])
        self.assertEqual(inventory.get_asset(chip)["current_holder"], "Ana Lima (0555)")
        self.assertEqual(inventory.get_asset(chip)["custom_data"]["numero_linha"], line)

        swap = tickets.create_ticket(self.templates["troca-chip-danificado"], "C2", "", "", None, "", "Teste", [])
        phases = tickets.get_ticket(swap)["state"]["phases"]
        self.assertEqual([p["title"] for p in phases],
                         ["Coletando informações", "Preparando chip", "Preparando envio", "Enviado"])
        self.assertIn("descarte", [t["id"] for t in phases[-1]["tasks"]])

    def test_stock_grid_and_people_batch(self):
        phone_type = next(t for t in settings.list_entity_types() if t["slug"] == "celular-corporativo")
        form = {"type_id": str(phone_type["id"]), "fixed_display_name": "Galaxy A25",
                "row__numero_aparelho": ["93", "94"], "row__imei_1": ["111111111111111", "222222222222222"],
                "row__imei_2": ["", "333333333333333"]}
        status, headers, _ = asyncio.run(request("POST", "/ativos/novo", form=form))
        self.assertEqual(status, 303)
        items = {a["tag_code"]: a for a in inventory.list_assets(per_page=50, search="Galaxy A25")["items"]}
        self.assertEqual(items["111111111111111"]["custom_data"]["numero_aparelho"], "93")
        self.assertEqual(items["222222222222222"]["custom_data"]["imei_2"], "333333333333333")
        # Nº do aparelho repetido e código repetido são barrados
        again = dict(form, **{"row__imei_1": ["444444444444444"], "row__numero_aparelho": ["93"], "row__imei_2": [""]})
        status, _, body = asyncio.run(request("POST", "/ativos/novo", form=again))
        self.assertEqual(status, 422)
        self.assertIn("Nº do aparelho 93".encode(), body)
        dup = dict(form, **{"row__imei_1": ["555555555555555", "555555555555555"], "row__numero_aparelho": ["", ""]})
        status, _, body = asyncio.run(request("POST", "/ativos/novo", form=dup))
        self.assertIn("repetido".encode(), body)

        people = {"row__name": ["Ana A", "Bia B", ""], "row__registration": ["7001", "7002", ""],
                  "row__cr_code": ["0509", "9999", ""], "row__cr_name": ["", "CR Novo", ""],
                  "row__role": ["Gerente", "", ""], "row__email": ["ana@x.com", "", ""], "row__address": ["", "", ""]}
        status, _, _ = asyncio.run(request("POST", "/ativos/usuarios/lote", form=people))
        self.assertEqual(status, 303)
        users = {u["registration"]: u for u in inventory.list_users()}
        self.assertEqual(users["7001"]["hierarchy_id"], self.cr)
        self.assertEqual(users["7002"]["cr_name"], "CR Novo")
        status, _, body = asyncio.run(request("POST", "/ativos/usuarios/lote", form={
            "row__name": ["Ana de novo"], "row__registration": ["7001"], "row__cr_code": ["0509"],
            "row__cr_name": [""], "row__role": [""], "row__email": [""], "row__address": [""]}))
        self.assertIn("Linha 1".encode(), body)

    def test_asset_management_flows_and_global_search(self):
        inventory.create_user("Alice Prado", "1001", self.cr, email="a@x.com", role="Gerente", address="Rua 1")
        inventory.create_user("Bruno Lima", "1002", self.cr, email="b@x.com", role="Supervisor", address="Rua 2")
        phone = self.phone()
        inventory.register_movement(phone, "Entrega", "em_uso", "Alice Prado (1001)", self.cr, "Teste", "")

        def run(ticket, values_by_phase):
            for index, values in enumerate(values_by_phase):
                phase = tickets.get_ticket(ticket)["state"]["phases"][index]
                result = tickets.complete_phase_and_advance(
                    ticket, index, [t["id"] for t in phase["tasks"]], values, "", "Teste")
                if not result["ok"]:
                    return result
            return {"ok": True}

        def start(slug, ref, path=f"/ativos/{phone}/acao", **extra):
            status, headers, _ = asyncio.run(request("POST", path, form={"slug": slug, "external_ref": ref, **extra}))
            self.assertEqual(status, 303)
            location = headers[b"location"].decode()
            self.assertIn("/chamados/", location, location)
            return int(location.split("?")[0].rsplit("/", 1)[-1])

        # Ficha do item mostra com quem está e as ações
        _, _, body = asyncio.run(request("GET", f"/ativos/{phone}"))
        self.assertIn(b"Alice Prado", body)
        self.assertIn("Transferir para outra pessoa".encode(), body)

        # Transferência Alice -> Bruno
        ticket = start("transferencia-ativo", "T-1")
        _, _, body = asyncio.run(request("GET", f"/ativos/{phone}"))
        self.assertIn("Em atendimento".encode(), body)
        self.assertTrue(run(ticket, [{"novo_responsavel": "1002"}, {}])["ok"])
        self.assertEqual(inventory.get_asset(phone)["current_holder"], "Bruno Lima (1002)")
        self.assertEqual(inventory.get_asset(phone)["movements"][0]["movement_type"], "Transferência")
        self.assertEqual(inventory.get_asset(phone)["movements"][0]["from_holder"], "Alice Prado (1001)")

        # Devolução: pessoa vem preenchida; fica pendente e depois volta ao estoque
        ticket = start("devolucao-ativo", "D-1")
        state = tickets.get_ticket(ticket)
        self.assertEqual(state["kit_person"]["registration"], "1002")
        self.assertTrue(run(ticket, [{"quem_devolve": "1002"}])["ok"])
        self.assertEqual(inventory.get_asset(phone)["status_key"], "pendente_recolhimento")
        self.assertEqual(inventory.get_asset(phone)["current_holder"], "")
        phase = tickets.get_ticket(ticket)["state"]["phases"][1]
        self.assertTrue(tickets.complete_phase_and_advance(ticket, 1, [t["id"] for t in phase["tasks"]], {}, "", "T")["ok"])
        self.assertEqual(inventory.get_asset(phone)["status_key"], "disponivel")

        # Perda/roubo e desligamento a partir da pessoa
        inventory.register_movement(phone, "Entrega", "em_uso", "Alice Prado (1001)", self.cr, "Teste", "")
        ticket = start("desligamento-colaborador", "X-1", path="/ativos/usuarios/acao", registration="1001")
        self.assertEqual([a["asset_id"] for a in tickets.get_ticket(ticket)["linked_assets"]], [phone])
        tickets.update_ticket_status_and_notes(ticket, "cancelado", "", "Teste")
        ticket = start("perda-roubo-ativo", "P-1")
        self.assertTrue(run(ticket, [{"quem_estava": "1001", "ocorrencia": "Roubo", "data_ocorrencia": "2026-12-01"}, {}])["ok"])
        self.assertEqual(inventory.get_asset(phone)["status_key"], "perdido_roubado")

        # Busca geral acha pessoa, item e chamados ligados
        _, _, body = asyncio.run(request("GET", "/buscar", query={"q": "Alice"}))
        self.assertIn(b"Alice Prado", body)
        _, _, body = asyncio.run(request("GET", "/buscar", query={"q": "012345678901234"}))
        self.assertIn(b"P-1", body)

    def test_scoped_and_multi_search_ticket_filters_and_cr_batch(self):
        chip = self.sim()
        phone = self.phone()
        # ICCID: vários de uma vez, com o que não existe marcado
        _, _, body = asyncio.run(request("GET", "/buscar", query={
            "q": "89550000000000000001" + chr(10) + "11111111111111111111", "em": "iccid"}))
        self.assertIn("1 não encontrados".encode(), body)
        self.assertIn(f'href="/ativos/{chip}"'.encode(), body)
        # Filtro IMEI não traz o chip
        _, _, body = asyncio.run(request("GET", "/buscar", query={"q": "8955", "em": "imei"}))
        self.assertNotIn(f'href="/ativos/{chip}"'.encode(), body)
        # Linha: acha pelo número digitado de qualquer jeito
        tickets.register_phone_line("(11) 95555-1234")
        _, _, body = asyncio.run(request("GET", "/buscar", query={"q": "95555 1234", "em": "linha"}))
        self.assertIn(b"(11) 95555-1234", body)
        # CR: mostra pessoas e itens do CR
        inventory.create_user("Carla CR", "3001", self.cr)
        _, _, body = asyncio.run(request("GET", "/buscar", query={"q": "0509", "em": "cr"}))
        self.assertIn(b"Carla CR", body)
        self.assertIn(f'href="/ativos/{phone}"'.encode(), body)
        # Chamados: vários números e "só os meus"
        a = self.delivery()
        b = tickets.create_ticket(self.templates["entrega-so-aparelho"], "OUTRO-9", "", "", None, "", "Outro técnico", [])
        found = tickets.list_tickets(search="EXTERNO, OUTRO-9")["items"]
        self.assertEqual({t["id"] for t in found}, {a, b})
        self.assertEqual([t["id"] for t in tickets.list_tickets(technician="Outro técnico")["items"]], [b])
        # Vários CRs colando do Excel; o repetido é ignorado
        status, headers, _ = asyncio.run(request("POST", "/configuracao/hierarquias/lote", form={
            "tree_name": "Centros de Custo (CR)", "row__code": ["0509", "7777"], "row__name": ["CEPACOL", "Nova Unidade"]}))
        self.assertEqual(status, 303)
        self.assertIn("1%20CR".encode(), headers[b"location"])
        codes = [n["code"] for n in settings.list_hierarchy_trees()["Centros de Custo (CR)"]]
        self.assertIn("7777", codes)
        self.assertEqual(codes.count("0509"), 1)

    def test_cr_menus_show_only_crs_and_keep_used_places(self):
        operadora = settings.create_hierarchy_node("Operadoras & Contratos", "Vivo Empresas Teste", "VIVO-X")
        local = settings.create_hierarchy_node("Localização / Setor", "Sede Usada", "SEDE-U")
        inventory.create_user("Pessoa Sede", "4001", local)
        _, _, body = asyncio.run(request("GET", "/ativos/novo"))
        self.assertIn(f'<option value="{self.cr}"'.encode(), body)
        self.assertNotIn(f'<option value="{operadora}"'.encode(), body)
        self.assertIn(f'<option value="{local}"'.encode(), body)

    def test_chip_goes_inside_phone_and_line_goes_to_chip(self):
        inventory.create_user("Pessoa C", "0333", self.cr)
        phone, chip = self.phone(), self.sim()
        ticket = tickets.create_ticket(self.templates["entrega-por-item"], "KIT", "", "", self.cr, "", "Teste",
                                       [{"asset_id": phone, "asset_role": "Principal"}])
        # O chip vem do estoque direto para dentro do aparelho
        tickets.pair_chip_with_device(ticket, phone, chip, "Teste")
        item = {a["asset_id"]: a for a in tickets.get_ticket(ticket)["linked_assets"]}
        self.assertEqual(item[chip]["device_id"], phone)
        self.assertEqual([c["asset_id"] for c in item[phone]["chips"]], [chip])
        # Quem recebe o aparelho recebe o chip; a linha é escolhida no chip
        tickets.set_item_recipient(ticket, phone, "0333", "Teste")
        line = tickets.register_phone_line("(11) 93333-0001")
        tickets.set_item_recipient(ticket, chip, "0333", "Teste", item_line=line)
        self.assertEqual(tickets.get_ticket(ticket)["state"]["item_recipients"][str(chip)], "0333")
        _, _, body = asyncio.run(request("GET", f"/chamados/{ticket}"))
        self.assertIn(b"Chip deste aparelho", body)
        self.assertNotIn(f'id="ticket-item-{chip}"'.encode(), body)
        # Na entrega: linha gravada no chip, chip ligado ao aparelho
        phase = tickets.get_ticket(ticket)["state"]["phases"][0]
        self.assertTrue(tickets.complete_phase_and_advance(
            ticket, 0, [t["id"] for t in phase["tasks"]], {}, "", "Teste")["ok"])
        stored_chip = inventory.get_asset(chip)["custom_data"]
        self.assertEqual(stored_chip["numero_linha"], line)
        self.assertEqual(stored_chip["aparelho_vinculado"], "012345678901234")
        self.assertEqual(inventory.get_asset(phone)["custom_data"].get("linha_vinculada"), line)
        self.assertEqual(inventory.get_asset(chip)["current_holder"], "Pessoa C (0333)")

    def test_item_delivery_with_different_people_and_single_phone_limit(self):
        other_cr = settings.create_hierarchy_node("Centros de Custo (CR)", "Destino do chip", "0510")
        inventory.create_user("Pessoa A", "0111", self.cr)
        inventory.create_user("Pessoa B", "0222", other_cr)
        phone, chip = self.phone(), self.sim()
        second_phone = self.phone("023456789012345")
        form = {
            "template_id": self.templates["entrega-por-item"], "external_ref": "ENTREGA-MISTA",
            "initial_asset_id": [phone, chip], "initial_asset_recipient": ["0111", "0222"],
        }
        code, headers, _ = asyncio.run(request("POST", "/chamados/novo", form=form))
        self.assertEqual(code, 303)
        ticket_id = int(headers[b"location"].decode().split("?")[0].rsplit("/", 1)[-1])
        _, _, body = asyncio.run(request("GET", f"/chamados/{ticket_id}"))
        self.assertIn(b"Resumo do chamado", body)
        self.assertIn(b"Pessoa A", body)
        self.assertIn(b"Pessoa B", body)
        self.assertLess(body.index(b'id="active-phase"'), body.index(b'id="ticket-followup"'))
        self.assertIn(f'id="ticket-item-{phone}"'.encode(), body)
        line = tickets.register_phone_line("(11) 92345-0001")
        code, headers, _ = asyncio.run(request("POST", f"/chamados/{ticket_id}/ativos/{chip}/destinatario",
                                              form={"recipient_registration": "0222", "item_line": line,
                                                    "item_iccid": "89550000000000000009",
                                                    "item_notes": "Pendente confirmar operadora"}))
        self.assertEqual(code, 303)
        self.assertNotIn(b"err=", headers[b"location"])
        self.assertFalse(inventory.get_asset(chip)["custom_data"]["numero_linha"])
        with self.assertRaises(ValueError):
            tickets.link_asset_to_ticket(ticket_id, second_phone, "Principal", "Teste", "0111")
        self.assertTrue(tickets.complete_phase_and_advance(
            ticket_id, 0, ["conferir_itens"], {}, "Entregue com termo", "Teste",
        )["ok"])
        self.assertEqual(inventory.get_asset(phone)["current_holder"], "Pessoa A (0111)")
        self.assertEqual(inventory.get_asset(chip)["current_holder"], "Pessoa B (0222)")
        self.assertEqual(inventory.get_asset(chip)["hierarchy_id"], other_cr)
        stored_chip = inventory.get_asset(chip)["custom_data"]
        self.assertEqual(stored_chip["numero_linha"], line)
        self.assertEqual(stored_chip["iccid"], "89550000000000000001")
        _, _, cards = asyncio.run(request("GET", f"/chamados/{ticket_id}"))
        self.assertIn(b"Pendente confirmar operadora", cards)
        self.assertIn(line.encode(), cards)

        with self.assertRaises(ValueError):
            inventory.register_movement(second_phone, "Entrega", "em_uso", "Pessoa A", self.cr, "Teste", "")
        inventory.register_movement(phone, "Devolucao", "", "", self.cr, "Teste", "")
        inventory.register_movement(second_phone, "Entrega", "em_uso", "Pessoa A (0111)", self.cr, "Teste", "")
        _, _, history = asyncio.run(request("GET", f"/chamados/{ticket_id}"))
        self.assertIn(b"Entregue a Pessoa A (0111)", history)
        self.assertIn(b"Entrega-MISTA".upper(), history)

        another_chip = inventory.create_assets(
            2, ["89550000000000000002"], "Outro chip", self.cr, "", {"operadora": "Vivo"}, "Teste",
        )[0]
        only_chip = tickets.create_ticket(
            self.templates["entrega-por-item"], "CHIP", "", "", None, "", "Teste", [{"asset_id": another_chip}],
        )
        self.assertFalse(tickets.complete_phase_and_advance(only_chip, 0, ["conferir_itens"], {}, "", "Teste")["ok"])
        code, _, _ = asyncio.run(request("POST", f"/chamados/{only_chip}/ativos/{another_chip}/destinatario",
                                         form={"recipient_registration": "0111"}))
        self.assertEqual(code, 303)
        self.assertTrue(tickets.complete_phase_and_advance(only_chip, 0, ["conferir_itens"], {}, "", "Teste")["ok"])
        self.assertEqual(inventory.get_asset(another_chip)["current_holder"], "Pessoa A (0111)")

    def test_followup_persists_phase_values_and_checks_limit_again_on_delivery(self):
        inventory.create_user("Pessoa A", "0111", self.cr)
        inventory.create_user("Pessoa B", "0222", self.cr)
        first = self.phone()
        second = self.phone("023456789012345")
        extra = self.phone("034567890123456")
        ticket = tickets.create_ticket(self.templates["entrega-por-item"], "CONFIRMA", "", "", self.cr, "", "Teste", [
            {"asset_id": first, "recipient_registration": "0111"},
            {"asset_id": second, "recipient_registration": "0222"},
        ])
        inventory.register_movement(extra, "Entrega", "em_uso", "Pessoa B (0222)", self.cr, "Teste", "")
        result = tickets.complete_phase_and_advance(ticket, 0, ["conferir_itens"], {}, "Manter rascunho", "Teste")
        self.assertFalse(result["ok"])
        self.assertIn("034567890123456", result["errors"][0])
        self.assertFalse(inventory.get_asset(first)["current_holder"])
        self.assertEqual(tickets.get_ticket(ticket)["state"]["phases"][0]["phase_notes"], "Manter rascunho")

        kit = self.delivery(model="entrega-celular-e-chip")
        phase = tickets.get_ticket(kit)["state"]["phases"][0]
        fields = phase["fields"]
        self.assertTrue(fields)
        key = fields[0]["key"]
        code, _, body = asyncio.run(request("POST", f"/chamados/{kit}/fases/0/processar", form={
            "action_mode": "save_inline", f"field__{key}": "11999998888", "phase_notes": "Protocolo AB-123",
        }))
        self.assertEqual(code, 200)
        self.assertIn(b"11999998888", body)
        self.assertIn(b"Protocolo AB-123", body)
        saved = tickets.get_ticket(kit)["state"]["phases"][0]
        self.assertEqual(saved["field_values"][key], "11999998888")
        _, _, body = asyncio.run(request("GET", f"/chamados/{kit}", query={"phase": 1}))
        self.assertIn(b"Protocolo AB-123", body)

    def test_stock_search_explains_reservation_and_requester_is_separate(self):
        inventory.create_user("Pessoa que abriu", "0123", self.cr)
        phone = self.phone()
        reserved = self.delivery(assets=[phone])
        searching = self.delivery()
        code, _, body = asyncio.run(request("GET", f"/chamados/{searching}", query={
            "asset_q": "012345678901234", "itens": "true",
        }))
        self.assertEqual(code, 200)
        self.assertIn(b"Reservado em outro chamado", body)
        self.assertIn(f'href="/chamados/{reserved}"'.encode(), body)
        self.assertNotIn(f'name="asset_id" value="{phone}"'.encode(), body)
        tickets.unlink_asset_from_ticket(reserved, phone, "Teste")
        _, _, body = asyncio.run(request("GET", f"/chamados/{searching}", query={
            "asset_q": "012345678901234", "itens": "true",
        }))
        self.assertIn(f'name="asset_id" value="{phone}"'.encode(), body)
        code, headers, _ = asyncio.run(request("POST", "/chamados/novo", form={
            "template_id": self.templates["entrega-so-aparelho"], "external_ref": "SOLICITANTE",
            "requester_name": "Pessoa que abriu (0123)",
        }))
        self.assertEqual(code, 303)
        ticket_path = headers[b"location"].decode()
        ticket_id = int(ticket_path.rsplit("/", 1)[-1])
        ticket = tickets.get_ticket(ticket_id)
        self.assertEqual(ticket["requester_name"], "Pessoa que abriu (0123)")
        self.assertIsNone(ticket["hierarchy_id"])
        _, _, body = asyncio.run(request("GET", ticket_path))
        self.assertNotIn(b'value="Pessoa que abriu (0123)" selected', body)

    def test_network_requires_credentials_and_blocks_cross_origin_posts(self):
        self.assertEqual(asyncio.run(request("GET", "/ativos"))[0], 200)
        self.assertEqual(asyncio.run(request("GET", "/ativos", host="192.0.2.2"))[0], 403)
        with patch.dict(os.environ, {"SUPORTE_TI_PASSWORD": "senha-temporaria-de-teste"}):
            self.assertEqual(asyncio.run(request("GET", "/ativos", host="192.0.2.2"))[0], 401)
            auth = "Basic " + base64.b64encode(b"equipe:senha-temporaria-de-teste").decode()
            headers = {"authorization": auth, "host": "localhost:8000"}
            self.assertEqual(asyncio.run(request("GET", "/ativos", host="192.0.2.2", headers=headers))[0], 200)
            headers["origin"] = "http://example.invalid"
            self.assertEqual(asyncio.run(request("POST", "/ativos/usuarios", form={}, headers=headers))[0], 403)
