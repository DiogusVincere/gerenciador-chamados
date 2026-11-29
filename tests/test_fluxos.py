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
        for path in ("/", "/ativos", "/ativos/novo", "/ativos/usuarios", "/chamados",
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
