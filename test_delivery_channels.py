import copy
import http.client
import json
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

import app


WA_GROUP = "12345@g.us"
TG_GROUP = "-10012345"
WA_OTHER = "67890@g.us"
SHEET_A = "demoSpreadsheetAlpha12345"
SHEET_B = "demoSpreadsheetBravo67890"
REAL_TELEGRAM_API = app.telegram_api


class DeliveryChannelTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        local_state = patch.multiple(
            app, CONFIG_PATH=root / "config.json", TASK_RUNS_PATH=root / "runs.json",
            SUBMISSIONS_PATH=root / "submissions.json",
            TERMINOLOGY_PATH=root / "terminology.json",
            SEND_HISTORY_PATH=root / "history.json", LOG_PATH=root / "app.log",
            STATE=copy.deepcopy(app.STATE), STOP_EVENT=threading.Event(), DELIVERY_PREVIEWS={},
            USER_LANGUAGES_PATH=root / "languages.json", USER_NAMES_PATH=root / "names.json",
            FORM_PROGRESS_PATH=root / "forms.json",
            FORM_STATES={}, WHATSAPP_BUTTONS={},
        )
        self.addCleanup(local_state.stop)
        local_state.start()
        for target in ("set_windows_startup", "windows_startup_enabled", "sync_scheduler", "backfill_missing_equipes"):
            mock = patch.object(app, target, return_value=False)
            self.addCleanup(mock.stop)
            mock.start()

        self.whatsapp_online = True
        self.send_to_whatsapp = True
        self.sent = []
        self.wa_message_count = 0
        whatsapp = patch.object(app, "_whatsapp_bridge_request", side_effect=self.whatsapp)
        telegram = patch.object(app, "telegram_api", side_effect=self.telegram)
        for mock in (whatsapp, telegram, patch.object(app, "_whatsapp_send_delay", return_value=0),
                     patch.object(app.time, "sleep"), patch.object(app.STOP_EVENT, "wait"),
                     patch.object(app.TELEGRAM_STOP_EVENT, "wait")):
            self.addCleanup(mock.stop)
            mock.start()

    def whatsapp(self, method, path, payload=None, timeout=None):
        if path == "/status":
            return {"connected": self.whatsapp_online, "account_jid": "test-account"}
        self.assertEqual(method, "POST")
        self.assertIn(path, {"/send", "/poll"})
        if not self.send_to_whatsapp:
            raise RuntimeError("WhatsApp unavailable")
        self.sent.append(("whatsapp", payload["jid"], payload["text"]))
        self.wa_message_count += 1
        return {"message_id": payload.get("message_id") or f"test-wa-{self.wa_message_count}"}

    def telegram(self, config, method, payload):
        self.assertEqual(method, "sendMessage")
        self.sent.append(("telegram", payload["chat_id"], payload["text"]))
        return {"message_id": 123}

    def configure(self, mode):
        return app.save_config({
            "telegram_bot_token": "42:test",
            "slots": {"13h": {
                "send_time": "09:00", "urls": [SHEET_A],
                "recipients": [WA_GROUP], "send_channel": mode,
                "telegram_recipients": f"{TG_GROUP}\n{TG_GROUP}",
            }},
        })

    def start_api(self):
        server = app._SingleInstanceHTTPServer(("127.0.0.1", 0), app.Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        connection = http.client.HTTPConnection(*server.server_address, timeout=5)
        self.addCleanup(connection.close)
        return connection

    def request_api(self, connection, method, path, body=None, status=200):
        connection.request(method, path, None if body is None else json.dumps(body))
        response = connection.getresponse()
        body = json.loads(response.read())
        self.assertEqual(response.status, status, body)
        return body

    def test_imported_terms_apply_to_new_messages_and_keep_legacy_replies_valid(self):
        connection = self.start_api()
        config = {"bot_language": "fr"}
        custom = {"fr": {"activity": "Atelier", "name_label": "Nom du membre"}}
        self.request_api(connection, "POST", "/api/terminology", custom)
        self.assertIn("Nom du membre :", app.form_template(config))
        self.assertEqual(app.terms_for(config)["reference_date"], "Date de référence")
        for label in ("Nom du membre", "Nom de la personne"):
            result = app.parse_form_response(f"{label} : Anne\nSon numéro : 0600000000", config)
            self.assertEqual(result, {"participant_name": "Anne", "phone": "0600000000"})
        with patch.object(app, "label_fingerprint", return_value="1415e796a9aef0cc"):
            result = app.parse_form_response("Nom de contact : Anne\nSon numéro : 0600000000", config)
            self.assertEqual(result, {"participant_name": "Anne", "phone": "0600000000"})
        item = {"_date": date.today().isoformat(), "marker_links": ["https://example.test/registration"]}
        self.assertTrue(app.slot_link_messages(config, "13h", [item])[0].startswith("Atelier · 13h\n"))
        self.request_api(connection, "POST", "/api/terminology", {"fr": {"activity": ""}}, status=400)
        self.assertEqual(app.terms_for(config)["activity"], "Atelier")
        self.assertTrue(app.TERMINOLOGY_PATH.is_file())
        self.request_api(connection, "POST", "/api/terminology", {"fr": {}})
        self.assertFalse(app.TERMINOLOGY_PATH.exists())
        self.assertEqual(app.terms_for(config)["activity"], "Suivi")
        self.assertTrue(app.slot_link_messages(config, "13h", [item])[0].startswith("Suivi · 13h\n"))
        self.request_api(connection, "POST", "/api/terminology", {})
        self.request_api(connection, "POST", "/api/terminology", custom)
        self.assertEqual(app.terms_for(config)["activity"], "Atelier")

    def test_manual_api_routes_each_mode_and_records_partial_failure(self):
        self.configure("both")
        connection = self.start_api()
        app.atomic_write_json(app.SEND_HISTORY_PATH, [{"jid": WA_GROUP, "status": "sent"}])
        item = {"slot": "13h", "_date": date.today().isoformat(), "marker_links": ["https://example.test/lesson"]}
        for mode, channels in (
            ("whatsapp", ["whatsapp"]), ("telegram", ["telegram"]), ("both", ["whatsapp", "telegram"]),
        ):
            with self.subTest(mode=mode):
                self.configure(mode)
                self.sent.clear()
                with patch.object(app, "scan_sheet", return_value=[item]):
                    preview = self.request_api(connection, "POST", "/api/scan?slot=13h")
                response = self.request_api(connection, "POST", "/api/send?slot=13h",
                                            {"preview_id": preview["preview_ids"]["13h"]})
                self.assertEqual([x["channel"] for x in response["deliveries"]], channels)
                expected = [] if mode == "both" else [mode, mode]
                self.assertEqual([x[0] for x in self.sent], expected)
                self.assertTrue(all(x["sent"] == 2 for x in response["deliveries"]))

        self.sent.clear()
        self.send_to_whatsapp = False
        self.request_api(connection, "POST", "/api/send?slot=13h", status=400)
        with patch.object(app, "scan_sheet", return_value=[{**item, "marker_links": ["https://example.test/another"]}]):
            self.request_api(connection, "POST", "/api/scan?slot=13h")
        response = self.request_api(connection, "POST", "/api/send?slot=13h")
        self.assertEqual([x[0] for x in self.sent], ["telegram"])
        self.assertEqual([x["unsent"] for x in response["deliveries"]], [2, 0])
        self.send_to_whatsapp = True
        self.sent.clear()
        retry = self.request_api(connection, "POST", "/api/send?slot=13h", {"retry": True})
        self.assertEqual([x[0] for x in self.sent], ["whatsapp"])
        self.assertEqual([x["unsent"] for x in retry["deliveries"]], [0, 0])
        history = self.request_api(connection, "GET", "/api/history")["history"]
        self.assertEqual({x.get("channel", "whatsapp") for x in history}, {"telegram", "whatsapp"})
        old_history = self.request_api(connection, "GET", "/api/whatsapp/history")["history"]
        self.assertTrue(all(row.get("channel", "whatsapp") == "whatsapp" for row in old_history))
        self.assertIn({"jid": WA_GROUP, "status": "sent"}, old_history)

    def test_scheduled_retry_keeps_progress_when_whatsapp_is_offline(self):
        config = self.configure("both")
        target = date.today().isoformat()
        key = "delivery:send:13h"
        self.whatsapp_online = False
        with patch.object(app, "run_scan", return_value={"messages": {"13h": ["链接"]}}) as scan:
            with self.assertRaisesRegex(RuntimeError, "WhatsApp"):
                app._send_scheduled_messages(config, "13h", target, {"target": target})
            saved = app.load_task_runs()[key]
            self.assertEqual([x["sent"] for x in saved["queue"]], [False, False, True, True])
            self.whatsapp_online = True
            self.assertTrue(app._send_scheduled_messages(config, "13h", target, saved))
            scan.assert_called_once_with(config, {"13h"}, save_preview=False)
        self.assertEqual([x[0] for x in self.sent], ["telegram", "telegram", "whatsapp", "whatsapp"])
        self.assertIsNone(app.load_task_runs()[key])

    def test_legacy_defaults_and_both_team_routes_are_preserved(self):
        app.atomic_write_json(app.CONFIG_PATH, {"slots": {"21h30": {
            "urls": ["https://example.test/team-sheet"],
            "equipes": {"3": {"chat_id": TG_GROUP, "whatsapp_group_jid": WA_GROUP}},
        }}})
        old = app.load_config()
        self.assertEqual(app.slot_delivery_targets(old, "21h30"), {"whatsapp": [WA_GROUP]})
        config = self.configure("telegram")
        self.assertEqual(config["slots"]["21h30"]["legacy_sheet_urls"], ["https://example.test/team-sheet"])
        self.assertEqual(app.slot_sheet_urls(config, "21h30", chat_id=WA_GROUP), [])
        self.assertEqual(app.equipe_for_chat_id(config, TG_GROUP), "3")
        self.assertEqual(app.equipe_for_chat_id(config, WA_GROUP), "3")
        self.assertEqual(config["slots"]["13h"]["telegram_recipients"], [TG_GROUP])
        with self.assertRaisesRegex(ValueError, "数字 Chat ID"):
            app.parse_telegram_recipients("@wrong")

    def test_existing_pending_queue_does_not_resend_or_add_new_channels(self):
        config = self.configure("both")
        target = date.today().isoformat()
        pending = {
            "target": target, "account_jid": "test-account",
            "routes": app.slot_route_signature(config, "13h", app.slot_delivery_targets(config, "13h")),
            "queue": [
                {"chat_id": WA_GROUP, "text": "已发送", "sent": True},
                {"chat_id": WA_GROUP, "text": "未发送", "sent": False},
            ],
        }
        with patch.object(app, "run_scan") as scan:
            self.assertTrue(app._send_scheduled_messages(config, "13h", target, pending))
            scan.assert_not_called()
        self.assertEqual(self.sent, [("whatsapp", WA_GROUP, "未发送")])

    def test_manual_and_scheduled_share_delivery_receipts_both_ways(self):
        config = self.configure("both")
        today = date.today().isoformat()
        item = {"slot": "13h", "_date": today, "marker_links": ["https://example.test/lesson"]}
        for manual_first in (True, False):
            with self.subTest(manual_first=manual_first):
                app.save_task_runs({"delivery:receipts": {}, "delivery:manual:13h": None})
                self.sent.clear()
                with patch.object(app, "scan_sheet", return_value=[item]):
                    app.run_scan(config, {"13h"})
                    actions = (
                        lambda: app.send_slot_manually(config, "13h"),
                        lambda: app._send_scheduled_messages(config, "13h", today, {}),
                    )
                    for action in (actions if manual_first else reversed(actions)):
                        action()
                self.assertEqual([message[0] for message in self.sent], ["whatsapp", "whatsapp", "telegram", "telegram"])
        poll = {"chat_id": WA_GROUP, "text": None}
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        self.assertNotEqual(app.delivery_receipt_key(config, today, "13h", "whatsapp", "account", poll),
                            app.delivery_receipt_key(config, tomorrow, "13h", "whatsapp", "account", poll))

    def test_scanning_another_slot_or_running_the_scheduler_keeps_manual_preview(self):
        config = self.configure("both")
        today = date.today().isoformat()
        first = {"slot": "13h", "_date": today, "marker_links": ["https://example.test/first"]}
        second = {"slot": "18h", "_date": today, "workbook": SHEET_B, "marker_links": ["https://example.test/second"]}
        newer = {"slot": "13h", "_date": today, "marker_links": ["https://example.test/newer"]}
        with patch.object(app, "scan_sheet", side_effect=([first], [second], [newer])):
            app.run_scan(config, {"13h"})
            app.run_scan({**config, "slots": {**config["slots"], "18h": {
                **config["slots"]["18h"], "urls": [SHEET_B],
            }}}, {"18h"})
            app.run_scan(config, {"13h"}, save_preview=False)
        app.send_slot_manually(config, "13h")
        for channel in ("whatsapp", "telegram"):
            message = next(text for platform, _, text in self.sent if platform == channel)
            self.assertIn("first", message)

    def group_config(self, both=False):
        return app.save_config({
            "telegram_bot_token": "42:test",
            "slots": {"18h": {
                "send_time": "14:00",
                "recipients": [WA_GROUP, WA_OTHER],
                "urls": [SHEET_A],
                "send_channel": "both" if both else "whatsapp",
                "telegram_recipients": [TG_GROUP] if both else [],
            }},
        })

    def sample(self, url, *_):
        return [{"_date": date.today().isoformat(), "marker": url,
                 "marker_links": ["https://example.test/" + url], "links": []}]

    def test_21h30_prompts_for_missing_route_instead_of_using_an_old_shared_sheet(self):
        label = "21h30"
        app.atomic_write_json(app.CONFIG_PATH, {"slots": {label: {
            "send_time": "18:00", "urls": [SHEET_A],
            "equipes": {"1": {"whatsapp_group_jid": WA_GROUP}, "2": {"whatsapp_group_jid": WA_GROUP}},
            "team_sheets": {"1": SHEET_B},
        }}})
        config = app.load_config()
        self.assertIn(SHEET_A, config["slots"][label]["legacy_sheet_urls"])
        with patch.object(app, "scan_one_sheet", side_effect=self.sample) as scan:
            preview = app.run_scan(config, {label})
            scan.assert_called_once()
            self.assertEqual(scan.call_args.args[0], SHEET_B)
            self.assertIn("请先填写专用表格链接", preview["previews"][label])
        with self.assertRaisesRegex(ValueError, "缺少专用表格"):
            app.send_slot_manually(config, label, preview_id=preview["preview_ids"][label])
        self.assertEqual(self.sent, [])

    def test_existing_unambiguous_21h30_group_link_stays_with_its_team(self):
        app.atomic_write_json(app.CONFIG_PATH, {"slots": {"21h30": {
            "urls": [SHEET_B], "group_sheets": {WA_GROUP: SHEET_A},
            "equipes": {"1": {"whatsapp_group_jid": WA_GROUP, "chat_id": TG_GROUP}},
        }}})
        upgraded = app.load_config()["slots"]["21h30"]
        self.assertEqual(upgraded["legacy_sheet_urls"], [SHEET_B])
        self.assertEqual(upgraded["team_sheets"], {"1": SHEET_A})
        config = app.save_config({"slots": {"21h30": upgraded}})
        self.assertEqual(app.slot_sheet_urls(config, "21h30", chat_id=WA_GROUP), [SHEET_A])
        self.assertEqual(app.slot_sheet_urls(config, "21h30", chat_id=TG_GROUP), [SHEET_A])
        app.save_config({"slots": {"21h30": {**upgraded, "team_sheets": {}}}})
        self.assertEqual(app.slot_sheet_urls(app.load_config(), "21h30", chat_id=WA_GROUP), [])

    def test_shared_and_dedicated_sheets_route_both_channels(self):
        for slot in ("13h", "18h", "21h30"):
            with self.subTest(slot=slot):
                settings = {
                    "send_time": "12:00",
                    "urls": [SHEET_A], "group_sheets": {WA_GROUP: SHEET_A, WA_OTHER: SHEET_B, TG_GROUP: SHEET_B},
                    "recipients": [WA_GROUP, WA_OTHER],
                    "send_channel": "both", "telegram_recipients": [TG_GROUP],
                    "equipes": {"1": {"whatsapp_group_jid": WA_GROUP}, "2": {"whatsapp_group_jid": WA_OTHER}},
                }
                if slot == "21h30":
                    settings["urls"] = []
                    settings["team_sheets"] = {"1": SHEET_A, "2": SHEET_B}
                other_sheet = SHEET_B if slot == "21h30" else SHEET_A
                app.save_config({"telegram_bot_token": "42:test", "slots": {slot: settings}})
                config = app.load_config()
                self.assertEqual(app.slot_sheet_urls(config, slot, chat_id=WA_GROUP), [SHEET_A])
                self.assertEqual(app.slot_sheet_urls(config, slot, chat_id=WA_OTHER), [other_sheet])
                self.assertEqual(app.single_form_workbook(config, slot, TG_GROUP), other_sheet)
                self.sent.clear()

                with patch.object(app, "scan_one_sheet", side_effect=self.sample) as scan:
                    preview = app.run_scan(config, {slot})
                    self.assertEqual(scan.call_count, 2 if slot == "21h30" else 1)
                    self.assertEqual(preview["counts"][slot], scan.call_count)
                    app.send_slot_manually(config, slot, preview_id=preview["preview_ids"][slot])
                links = [(chat, message) for _, chat, message in self.sent
                         if "https://example.test/" in message]
                self.assertEqual({chat for chat, _ in links}, {WA_GROUP, WA_OTHER, TG_GROUP})
                for chat, message in links:
                    expected = SHEET_A if chat == WA_GROUP else other_sheet
                    self.assertIn(expected, message)
                    self.assertNotIn(SHEET_B if expected == SHEET_A else SHEET_A, message)

    def test_group_link_lookup_uses_the_workbook_of_each_slot(self):
        config = app.save_config({"slots": {
            "13h": {"send_time": "13:00", "recipients": [WA_GROUP], "urls": [SHEET_A]},
            "18h": {"send_time": "18:00", "recipients": [WA_GROUP], "urls": [SHEET_B]},
        }})
        today = date.today()
        with patch.object(app, "scan_one_sheet", side_effect=self.sample):
            items = app.scan_sheet(config, {"13h", "18h"}, today, chat_id=WA_GROUP)
            self.assertEqual({item["slot"]: item["workbook"] for item in items}, {"13h": SHEET_A, "18h": SHEET_B})
            self.assertTrue(app.answer_seance_link(config, WA_GROUP, {"id": 10}, 1))
        self.assertIn(SHEET_A, self.sent[-1][2])
        self.assertIn(SHEET_B, self.sent[-1][2])
        old_record = {"slot": "13h", "target_date": today.isoformat(), "chat_id": WA_GROUP,
                      "target_spreadsheet_id": SHEET_B, "target_sheet_id": 15}
        with patch.object(app, "find_backfill_sheet", return_value={}) as find:
            app.submission_sheet(old_record, config, require_origin=True)
            self.assertEqual(find.call_args.kwargs["workbook"], SHEET_B)
            self.assertEqual(find.call_args.kwargs["tab_id"], 15)

    def test_21h30_same_group_uses_separate_team_tables_and_polls(self):
        config = app.save_config({"slots": {"21h30": {
            "send_time": "18:00",
            "equipes": {"1": {"whatsapp_group_jid": WA_GROUP}, "2": {"whatsapp_group_jid": WA_GROUP}},
            "team_sheets": {"1": SHEET_A, "2": SHEET_B},
        }}})
        self.assertEqual(app.load_config()["slots"]["21h30"]["team_sheets"], {"1": SHEET_A, "2": SHEET_B})
        self.assertIsNone(app.equipe_for_chat_id(config, WA_GROUP, "21h30"))
        with patch.object(app, "scan_one_sheet", side_effect=self.sample) as scan:
            preview = app.run_scan(config, {"21h30"})
            self.assertEqual(scan.call_count, 2)
            first, second = preview["team_previews"]
            self.assertEqual((first["team"], second["team"]), ("1", "2"))
            self.assertIn(SHEET_A, first["text"])
            self.assertNotIn(SHEET_B, first["text"])
            self.assertIn(SHEET_B, second["text"])
            self.assertIn("21h30 · B · Souhaitez", second["text"])
            body = preview["previews"]["21h30"]
            self.assertIn("21h30 · A", body)
            self.assertIn("21h30 · B", body)
            result = app.send_slot_manually(config, "21h30", preview_id=preview["preview_ids"]["21h30"])
            self.assertEqual(len(result["message_ids"]), 4)
            self.assertIn(SHEET_A, self.sent[0][2])
            self.assertNotIn(SHEET_B, self.sent[0][2])
            self.assertIn("21h30 · A", self.sent[1][2])
            self.assertIn(SHEET_B, self.sent[2][2])
            self.assertNotIn(SHEET_A, self.sent[2][2])
            self.assertIn("21h30 · B", self.sent[3][2])
            self.sent.clear()
            app._send_scheduled_messages(config, "21h30", date.today().isoformat(), {})
            self.assertEqual(self.sent, [])
            app.answer_seance_link(config, WA_GROUP, {"id": 4}, 1)
            self.assertIn("utilisez le message", self.sent[-1][2])
            for poll_id, poll in app.load_whatsapp_followups().items():
                voter_id = str(123456780 + int(poll["equipe"]))
                with patch.object(app, "telegram_api", REAL_TELEGRAM_API):
                    app.handle_whatsapp_event({
                        "chat_id": WA_GROUP, "sender_jid": f"{voter_id}@s.whatsapp.net", "sender_name": "Test",
                        "poll_id": poll_id, "poll_choice": "yes", "message_id": poll_id,
                    })
                state = app.FORM_STATES[(WA_GROUP, voter_id)]
                self.assertEqual(state["equipe"], poll["equipe"])
                self.assertEqual(state["source_workbook_id"], {"1": SHEET_A, "2": SHEET_B}[poll["equipe"]])
                self.assertEqual(state["_step"], "seance")
                app.answer_seance_link(config, WA_GROUP, {"id": voter_id}, 1)
                self.assertIn(state["source_workbook_id"], self.sent[-1][2])
        target = date.today()
        with patch.object(app, "google_get", return_value={"sheets": [{
            "properties": {"sheetId": 10, "title": f"{target.month}/{target.day}"},
        }]}) as get:
            sheet = app.find_backfill_sheet(config, "21h30", target, "2", chat_id=WA_GROUP)
            self.assertEqual(sheet["spreadsheet_id"], SHEET_B)
            self.assertIn(SHEET_B, get.call_args.args[0])

    def test_21h30_draft_previews_incomplete_groups_without_saving_or_sending(self):
        config = app.save_config({"slots": {"21h30": {"send_time": "21:30"}}})
        draft = {"send_time": "21:30", "enabled": True,
                 "equipes": {"1": {"whatsapp_group_jid": WA_GROUP}, "2": {"whatsapp_group_jid": WA_GROUP}},
                 "team_sheets": {"1": SHEET_A}}
        source = self.start_api()
        with patch.object(app, "scan_one_sheet", side_effect=self.sample) as scan:
            response = self.request_api(source, "POST", "/api/scan?slot=21h30", {"slots": {"21h30": draft}})
            scan.assert_called_once()
            first, second = response["team_previews"]
            self.assertIn(SHEET_A, first["text"])
            self.assertIn("缺少专用 Google 表格链接", second["text"])
            draft["team_sheets"] = {}
            empty = self.request_api(source, "POST", "/api/scan?slot=21h30", {"slots": {"21h30": draft}})
            self.assertEqual(scan.call_count, 1)
            self.assertEqual([row["count"] for row in empty["team_previews"]], [0, 0])
        self.assertEqual(app.load_config()["slots"]["21h30"], config["slots"]["21h30"])
        self.assertEqual(self.sent, [])

    def test_21h30_team_reads_both_months_and_freezes_both_for_december_invitation(self):
        class CalendarDate(date):
            @classmethod
            def today(cls):
                return cls(2026, 12, 1)

        other_book = "demoSpreadsheetOtherTeam12345"
        other_previous = "demoSpreadsheetOtherTeamPrevious12345"
        config = app.save_config({"slots": {"21h30": {
            "send_time": "18:00",
            "equipes": {"1": {"whatsapp_group_jid": WA_GROUP}, "2": {"whatsapp_group_jid": WA_GROUP}},
            "team_sheets": {"1": SHEET_B, "2": other_book},
            "team_previous_sheets": {"1": [SHEET_A, SHEET_A], "2": other_previous},
        }}})
        self.assertEqual(app.load_config()["slots"]["21h30"]["team_previous_sheets"],
                         {"1": SHEET_A, "2": other_previous})
        self.assertEqual(app.slot_sheet_urls(config, "21h30", "1", chat_id=WA_GROUP), [SHEET_B, SHEET_A])
        self.assertEqual(app.slot_sheet_urls(config, "21h30", "2", chat_id=WA_GROUP), [other_book, other_previous])

        def monthly_scan(url, *_):
            return [{**self.sample(url)[0], "_date": "2026-11-30" if url in {SHEET_A, other_previous} else "2026-12-01"}]

        with patch.object(app, "date", CalendarDate), patch.object(app, "scan_one_sheet", side_effect=monthly_scan):
            preview = app.run_scan(config, {"21h30"})
            team_a, team_b = preview["team_previews"]
            self.assertEqual([(team_a["team"], team_a["count"]), (team_b["team"], team_b["count"])],
                             [("1", 2), ("2", 2)])
            for value in (SHEET_A, SHEET_B, "11/30", "12/01"):
                self.assertIn(value, team_a["text"])
            self.assertNotIn(other_book, team_a["text"])
            self.assertIn(other_book, team_b["text"])
            self.assertIn(other_previous, team_b["text"])
            self.assertNotIn(SHEET_A, team_b["text"])
            sent = app.send_slot_manually(config, "21h30", preview_id=preview["preview_ids"]["21h30"])
            self.assertEqual(sent["message_count"], 6)
            polls = app.load_whatsapp_followups()
            team_a_poll = next(key for key, entry in polls.items() if entry["equipe"] == "1")
            with patch.object(app, "telegram_api", REAL_TELEGRAM_API):
                app.handle_whatsapp_event({"chat_id": WA_GROUP, "sender_jid": "123456789@s.whatsapp.net",
                                           "poll_id": team_a_poll, "poll_choice": "yes", "message_id": "month-vote"})
            state = app.FORM_STATES[(WA_GROUP, "123456789")]
            self.assertEqual(state["source_workbook_ids"], [SHEET_B, SHEET_A])
            self.assertEqual(state["invitation_date"], "2026-12-01")
            app.answer_seance_link(config, WA_GROUP, {"id": 123456789}, 2)
            self.assertIn(SHEET_A, self.sent[-1][2])
            self.assertNotIn(SHEET_B, self.sent[-1][2])

        record = {"id": "late-invitation", "slot": "21h30", "equipe": "1", "chat_id": WA_GROUP, "seance": "2",
                  "invitation_date": "2026-12-01", "submitted_at": "2026-12-02 00:04:00",
                  "name": "Filler", "participant_name": "Test", "phone": "0600000000",
                  "source_workbook_ids": [SHEET_B, SHEET_A]}

        def sheets(url):
            if "?fields=sheets.properties" in url:
                sheet = SHEET_A if SHEET_A in url else SHEET_B
                title = "Exemple 11/30" if sheet == SHEET_A else "Exemple 12/1"
                return {"sheets": [{"properties": {"sheetId": 10, "title": title,
                    "gridProperties": {"rowCount": 20, "columnCount": 64}}}]}
            values = [""] * 64
            values[13] = record["phone"]
            return {"values": [values]}

        with patch.object(app, "google_get", side_effect=sheets), patch.object(app, "google_write") as write:
            result = app.backfill_submission(record, config)
            self.assertEqual((result["target_date"], result["target_spreadsheet_id"]), ("2026-11-30", SHEET_A))
            self.assertEqual(app.submission_followup({**record, **result}, {"workbook": SHEET_A})["workbooks"],
                             [SHEET_B, SHEET_A])
            app.write_submissions([{**record, "id": "from-13h", "slot": "13h", "seance": "2", "attendance": "45 mins"}])
            app.transfer_attendance("from-13h", "2026-11-30", config=config)
            self.assertIn(SHEET_A + ":batchUpdate", write.call_args.args[0])

        updated = app.save_config({"slots": {"21h30": {
            **config["slots"]["21h30"], "team_sheets": {},
        }}})
        self.assertEqual(app.slot_sheet_urls(updated, "21h30", "1", chat_id=WA_GROUP), [SHEET_A])
        self.assertEqual(app.slot_sheet_urls(updated, "21h30", "2", chat_id=WA_GROUP), [other_previous])
        self.assertEqual(app.load_config()["slots"]["21h30"]["team_sheets"], {})

    def test_21h30_rejects_duplicate_dates_or_one_unreadable_month_for_one_team(self):
        cfg = app.save_config({"slots": {"21h30": {"send_time": "18:00",
            "equipes": {"1": {"whatsapp_group_jid": WA_GROUP}},
            "team_sheets": {"1": [SHEET_A, SHEET_B]}}}})
        with patch.object(app, "scan_one_sheet", side_effect=self.sample):
            result = app.run_scan(cfg, {"21h30"})
            self.assertIn("同一天", result["team_previews"][0]["text"])
            self.assertEqual(result["team_previews"][0]["count"], 0)
            with self.assertRaisesRegex(ValueError, "暂无可发送"):
                app.send_slot_manually(cfg, "21h30", preview_id=result["preview_ids"]["21h30"])
        def one_unreadable(url, *_):
            if url == SHEET_B:
                raise RuntimeError("unreadable")
            return self.sample(url)
        with patch.object(app, "scan_one_sheet", side_effect=one_unreadable):
            result = app.run_scan(cfg, {"21h30"})
            self.assertIn("读取失败", result["team_previews"][0]["text"])
            self.assertEqual(result["team_previews"][0]["count"], 0)
            with self.assertRaisesRegex(RuntimeError, "暂无内容"):
                app._send_scheduled_messages(cfg, "21h30", date.today().isoformat(), {})
        self.assertEqual(self.sent, [])
        target = date(2026, 12, 1)
        matching = {"sheets": [{"properties": {"sheetId": 10, "title": "12/1"}}]}
        with patch.object(app, "google_get", return_value=matching):
            with self.assertRaisesRegex(ValueError, "多个"):
                app.find_backfill_sheet(cfg, "21h30", target, "1", chat_id=WA_GROUP)

    def test_one_whatsapp_list_routes_all_slots_and_keeps_21h30_team_tables(self):
        contact = "123456789@s.whatsapp.net"
        previous_group = "11111@g.us"
        shared = "demoSpreadsheetSharedInvites12345"
        legacy = app.save_config({
            "whatsapp_group_teams": {WA_OTHER: "2"},
            "slots": {
                "13h": {"urls": [shared], "recipients": [WA_GROUP], "send_time": "09:00"},
                "18h": {"urls": [shared], "recipients": [WA_OTHER], "send_time": "14:00"},
                "21h30": {"send_time": "18:00", "team_sheets": {"1": SHEET_A, "2": SHEET_B, "3": SHEET_A},
                          "equipes": {"1": {"whatsapp_group_jid": WA_GROUP},
                                      "3": {"whatsapp_group_jid": previous_group}}},
            },
        })
        self.assertIsNone(legacy["whatsapp_recipients"])
        self.assertEqual(app.slot_whatsapp_recipients(legacy, "13h"), [WA_GROUP])
        self.assertEqual(app.slot_whatsapp_recipients(legacy, "18h"), [WA_OTHER])
        self.assertIn(previous_group, app.slot_whatsapp_recipients(legacy, "21h30"))
        roster = [WA_GROUP, WA_OTHER, contact]
        connection = self.start_api()
        self.request_api(connection, "POST", "/api/config", {"whatsapp_recipients": roster,
                                                              "whatsapp_contact_teams": {contact: "2"}})
        config = app.load_config()
        for slot in ("13h", "18h", "21h30"):
            self.assertEqual(app.slot_whatsapp_recipients(config, slot), roster)
            self.assertEqual(config["slots"][slot]["send_time"], legacy["slots"][slot]["send_time"])
            self.assertEqual(config["slots"][slot]["enabled"], legacy["slots"][slot]["enabled"])
            self.sent.clear()
            with patch.object(app, "scan_one_sheet", side_effect=self.sample):
                result = app.run_scan(config, {slot})
                app.send_slot_manually(config, slot, preview_id=result["preview_ids"][slot])
            self.assertEqual({chat for _, chat, _ in self.sent}, set(roster))
            matching = {chat: content for _, chat, content in self.sent if "https://example.test/" in content}
            for chat in roster:
                sheet = shared if slot != "21h30" else SHEET_A if chat == WA_GROUP else SHEET_B
                self.assertIn(sheet, matching[chat])
        cleared = app.save_config({"whatsapp_recipients": []})
        self.assertTrue(all(not app.slot_whatsapp_recipients(cleared, slot) for slot in ("13h", "18h", "21h30")))

    def test_21h30_shared_contact_without_a_team_cannot_receive_another_teams_tables(self):
        contact = "123456789@s.whatsapp.net"
        config = app.save_config({"whatsapp_recipients": [contact], "slots": {"21h30": {
            "send_time": "18:00",
            "equipes": {"1": {"whatsapp_group_jid": WA_GROUP}},
            "team_sheets": {"1": SHEET_A}, "recipients": [],
        }}})
        with patch.object(app, "scan_one_sheet", side_effect=self.sample) as scan:
            preview = app.run_scan(config, {"21h30"})
            scan.assert_not_called()
        recipient, = preview["team_previews"]
        self.assertEqual(recipient["chat_id"], contact)
        self.assertIn("统一收件人", recipient["text"])
        self.assertEqual(recipient["count"], 0)
        with self.assertRaisesRegex(ValueError, "缺少分组归属"):
            app.send_slot_manually(config, "21h30", preview_id=preview["preview_ids"]["21h30"])
        self.assertEqual(self.sent, [])

    def test_transfer_from_13h_resolves_the_21h30_group_by_team(self):
        config = app.save_config({"slots": {"21h30": {
            "send_time": "18:00",
            "team_sheets": {"2": SHEET_B},
            "equipes": {"2": {"whatsapp_group_jid": WA_OTHER}},
        }}})
        record = {"id": "test", "slot": "13h", "equipe": "2", "chat_id": WA_GROUP,
                  "target_spreadsheet_id": SHEET_A, "attendance": "45 mins", "phone": "0600000000"}
        with (
            patch.object(app, "load_submissions", return_value=[record]),
            patch.object(app, "update_submission"),
            patch.object(app, "google_get", side_effect=ValueError("test metadata")) as get,
        ):
            with self.assertRaisesRegex(ValueError, "test metadata"):
                app.transfer_attendance("test", date.today().isoformat(), config=config)
            self.assertIn(SHEET_B, get.call_args.args[0])
            self.assertNotIn(SHEET_A, get.call_args.args[0])

    def test_13h_legacy_links_scan_two_months_and_edits_do_not_restore_removed_links(self):
        class CalendarDate(date):
            @classmethod
            def today(cls):
                return cls(2026, 12, 2)

        app.atomic_write_json(app.CONFIG_PATH, {"slots": {"13h": {
            "legacy_sheet_urls": [SHEET_A, SHEET_B], "recipients": [], "send_time": "09:00",
        }}})
        raw_before = app.CONFIG_PATH.read_bytes()
        config = app.load_config()
        self.assertEqual(config["slots"]["13h"]["legacy_sheet_urls"], [])
        self.assertEqual(app.slot_sheet_urls(config, "13h"), [SHEET_A, SHEET_B])
        connection = self.start_api()

        def monthly_sheet(url, *_):
            item, = self.sample(url)
            return [{**item, "_date": {SHEET_A: "2026-11-30", SHEET_B: "2026-12-01"}[url]}]

        with patch.object(app, "date", CalendarDate), patch.object(app, "scan_one_sheet", side_effect=monthly_sheet) as scan:
            response = self.request_api(connection, "POST", "/api/scan?slot=13h", {"slots": {"13h": {
                **config["slots"]["13h"], "send_time": "10:00",
            }}})
            self.assertEqual(response["counts"]["13h"], 2)
            self.assertEqual([call.args[0] for call in scan.call_args_list], [SHEET_A, SHEET_B])
            self.assertIn("11/30", response["previews"]["13h"])
            self.assertIn("12/01", response["previews"]["13h"])
        self.assertEqual(app.CONFIG_PATH.read_bytes(), raw_before)
        self.assertEqual(app.slot_whatsapp_recipients(config, "13h"), [])
        self.assertEqual(self.sent, [])
        config = app.save_config({"slots": {"13h": {**config["slots"]["13h"], "urls_new": [SHEET_B]}}})
        self.assertEqual(app.slot_sheet_urls(config, "13h"), [SHEET_B])
        self.assertEqual(app.slot_sheet_urls(app.load_config(), "13h"), [SHEET_B])
        self.assertEqual(app.submission_followup({"slot": "13h", "source_workbook_ids": [SHEET_A, SHEET_B]},
                                                {"workbook": SHEET_A})["workbooks"], [SHEET_A, SHEET_B])

    def test_18h_restores_shared_months_and_previews_without_saving_or_picking_a_recipient(self):
        class CalendarDate(date):
            @classmethod
            def today(cls):
                return cls(2026, 12, 2)

        archived_book = "demoSpreadsheetPreviousGroup12345"
        app.atomic_write_json(app.CONFIG_PATH, {"slots": {"18h": {
            "legacy_sheet_urls": [SHEET_A, SHEET_B], "recipients": [], "send_time": "14:00",
            "group_sheets": {WA_GROUP: archived_book},
        }}})
        raw_before = app.CONFIG_PATH.read_bytes()
        config = app.load_config()
        self.assertEqual(app.slot_sheet_urls(config, "18h", chat_id=WA_GROUP), [SHEET_A, SHEET_B])
        self.assertEqual(app.slot_sheet_urls(config, "18h", chat_id=WA_OTHER), [SHEET_A, SHEET_B])

        def monthly_sheet(url, *_):
            day = "2026-11-30" if url == SHEET_A else "2026-12-01"
            return [{**self.sample(url)[0], "_date": day}]

        connection = self.start_api()
        with patch.object(app, "date", CalendarDate), patch.object(app, "scan_one_sheet", side_effect=monthly_sheet) as scan:
            response = self.request_api(connection, "POST", "/api/scan?slot=18h", {"slots": {"18h": {
                **config["slots"]["18h"], "send_time": "15:00",
            }}})
            self.assertEqual([call.args[0] for call in scan.call_args_list], [SHEET_A, SHEET_B])
            self.assertIn("11/30", response["previews"]["18h"])
            self.assertIn("12/01", response["previews"]["18h"])
        self.assertEqual(app.CONFIG_PATH.read_bytes(), raw_before)
        self.assertEqual(self.sent, [])
        app.save_config({"slots": {"18h": {"urls": [SHEET_B], "recipients": [], "send_time": "14:00"}}})
        saved = app.load_config()["slots"]["18h"]
        self.assertEqual(saved["urls"], [SHEET_B])
        self.assertEqual(saved["legacy_sheet_urls"], [])
        self.assertEqual(saved["group_sheets"], {WA_GROUP: archived_book})

    def test_18h_uses_shared_source_and_recorded_team_without_being_an_invitation_recipient(self):
        team_book = "demoSpreadsheetReturnTeam12345"
        config = app.save_config({
            "whatsapp_group_teams": {WA_GROUP: "1", WA_OTHER: "2"},
            "slots": {
                "13h": {"urls": [SHEET_A], "send_time": "09:00", "recipients": [WA_GROUP]},
                "18h": {"urls": [SHEET_B], "send_time": "14:00", "recipients": []},
                "21h30": {"send_time": "18:00", "team_sheets": {"2": team_book},
                          "equipes": {"2": {"whatsapp_group_jid": WA_OTHER}}},
            },
        })
        self.assertEqual(app.slot_whatsapp_recipients(config, "18h"), [])
        self.assertEqual(app.chat_slots(config, WA_GROUP), ["13h", "18h"])
        self.assertEqual(app.chat_slots(config, WA_OTHER), ["13h", "18h", "21h30"])
        self.assertEqual(app.chat_slots(config, "11111@g.us"), [])
        voter = {"chat_id": WA_OTHER, "sender_jid": "123456789@s.whatsapp.net", "sender_name": "Test"}
        today = date.today()
        with (
            patch.object(app, "telegram_api", REAL_TELEGRAM_API),
            patch.object(app, "finish_submission", return_value=(True, None)),
        ):
            app.handle_whatsapp_event({**voter, "text": "/start"})
            self.assertEqual(app.FORM_STATES[(WA_OTHER, "123456789")]["_step"], "slot")
            app.handle_whatsapp_event({**voter, "text": "18h"})
            state = app.FORM_STATES[(WA_OTHER, "123456789")]
            self.assertEqual((state["slot"], state["equipe"], state["_step"], state["source_workbook_id"]),
                             ("18h", "2", "seance", SHEET_B))
            app.handle_whatsapp_event({**voter, "text": "1"})
            app.handle_whatsapp_event({**voter, "text": today.strftime("%d/%m/%Y")})
            app.handle_whatsapp_event({**voter, "text": "Test\n0600000000"})
        record, = app.load_submissions()
        app.write_submissions([{**record, "attendance": "45 mins"}])

        def sheets(url):
            self.assertIn(team_book, url)
            if "?fields=sheets.properties" in url:
                return {"sheets": [{"properties": {"sheetId": 10, "title": f"{today.month}/{today.day}",
                    "gridProperties": {"rowCount": 20, "columnCount": 64}}}]}
            values = [""] * 64
            values[13] = record["phone"]
            return {"values": [values]}

        with patch.object(app, "google_get", side_effect=sheets), patch.object(app, "google_write") as write:
            updated_config = {**config, "whatsapp_group_teams": {WA_GROUP: "2", WA_OTHER: "1"}}
            transfer = app.transfer_attendance(record["id"], today.isoformat(), config=updated_config)
            self.assertTrue(transfer["attendance_transferred"])
            self.assertIn(team_book + ":batchUpdate", write.call_args.args[0])

    def test_13h_groups_share_invitation_sheets_and_transfer_to_their_recorded_teams(self):
        shared_november = "demoSharedNovember12345"
        shared_december = "demoSharedDecember67890"
        config = app.save_config({
            "whatsapp_group_teams": {WA_GROUP: "1", WA_OTHER: "2"},
            "automatic_reports_enabled": False,
            "slots": {
                "13h": {"urls": [shared_november, shared_december], "send_time": "09:00", "recipients": []},
                "21h30": {"team_sheets": {"1": SHEET_A, "2": SHEET_B}, "send_time": "18:00"},
            },
        })
        self.assertEqual(app.slot_whatsapp_recipients(config, "13h"), [])
        self.assertEqual(app.chat_slots(config, WA_GROUP), ["13h"])
        self.assertEqual(app.chat_slots(config, WA_OTHER), ["13h"])
        self.assertEqual(app.chat_slots(config, "90000@g.us"), [])
        today = date.today()
        with (
            patch.object(app, "telegram_api", REAL_TELEGRAM_API),
            patch.object(app, "finish_submission", return_value=(True, None)),
        ):
            for index, chat in enumerate((WA_GROUP, WA_OTHER), 1):
                voter = {"chat_id": chat, "sender_jid": f"{index}@s.whatsapp.net", "sender_name": "Test"}
                app.handle_whatsapp_event({**voter, "text": "/start"})
                form = app.FORM_STATES[(chat, str(index))]
                self.assertEqual((form["equipe"], form["_step"]), (str(index), "seance"))
                self.assertEqual(form["source_workbook_ids"], [shared_november, shared_december])
                app.handle_whatsapp_event({**voter, "text": "1"})
                app.handle_whatsapp_event({**voter, "text": today.strftime("%d/%m/%Y")})
                app.handle_whatsapp_event({**voter, "text": f"Test {index}\n060000000{index}"})

        records = app.load_submissions()
        self.assertEqual([(row["chat_id"], row["equipe"]) for row in records], [(WA_GROUP, "1"), (WA_OTHER, "2")])
        app.write_submissions([{**row, "attendance": "45 mins"} for row in records])
        updated_config = {**config, "whatsapp_group_teams": {WA_GROUP: "2", WA_OTHER: "1"}}

        def sheet_reader(url):
            if "?fields=sheets.properties" in url:
                return {"sheets": [{"properties": {"sheetId": 10, "title": f"{today.month}/{today.day}",
                                                "gridProperties": {"rowCount": 20, "columnCount": 64}}}]}
            values = [""] * 64
            values[13] = "0600000001" if SHEET_A in url else "0600000002"
            return {"values": [values]}

        with patch.object(app, "google_get", side_effect=sheet_reader), patch.object(app, "google_write") as write:
            for row in records:
                result = app.transfer_attendance(row["id"], today.isoformat(), config=updated_config)
                self.assertTrue(result["attendance_transferred"])
            self.assertEqual([call.args[0].rsplit("/", 1)[-1] for call in write.call_args_list],
                             [SHEET_A + ":batchUpdate", SHEET_B + ":batchUpdate"])

        missing = copy.deepcopy(config)
        missing["slots"]["21h30"]["team_sheets"].pop("1")
        missing["slots"]["21h30"]["group_sheets"][WA_GROUP] = SHEET_B
        with patch.object(app, "google_get") as read:
            with self.assertRaisesRegex(ValueError, "缺少回填表格"):
                app.transfer_attendance(records[0]["id"], today.isoformat(), config=missing)
            read.assert_not_called()

    def test_shared_slots_evening_transfer_can_run_with_invitation_and_report_timers_off(self):
        config = app.save_config({"automatic_reports_enabled": False, "slots": {
            "13h": {"urls": [SHEET_A], "send_time": "09:00", "enabled": False},
            "18h": {"urls": [SHEET_B], "send_time": "14:00", "enabled": False},
            "21h30": {"send_time": "18:00", "team_sheets": {"1": SHEET_B}, "enabled": False},
        }})
        self.assertTrue(app.scheduler_needed(config))
        with (
            patch.object(app, "transfer_due_attendance", side_effect=lambda *args, **kwargs: app.STOP_EVENT.set()) as transfer,
            patch.object(app, "_maybe_send_transfer_failure_summary"),
            patch.object(app, "_send_scheduled_messages") as invitations,
            patch.object(app, "send_due_reports") as reports,
        ):
            app.worker_loop()
        transfer.assert_called_once()
        self.assertEqual(transfer.call_args.kwargs, {"only_slots": {"13h", "18h"}})
        invitations.assert_not_called()
        reports.assert_not_called()

    def test_form_keeps_its_source_when_the_group_binding_changes(self):
        config = app.save_config({"slots": {"13h": {
            "send_time": "13:00", "recipients": [WA_GROUP], "urls": [SHEET_A],
        }}})
        state = {"slot": "13h"}
        app.FORM_STATES[(WA_GROUP, "4")] = state
        with patch.object(app, "_send_personal_form_message"):
            app.send_seance_question(config, WA_GROUP, {"id": 4})
            changed = app.save_config({"slots": {"13h": {
                "send_time": "13:00", "recipients": [WA_GROUP], "urls": [SHEET_B],
            }}})
            app.send_seance_question(changed, WA_GROUP, {"id": 4})
        self.assertEqual(state["source_workbook_id"], SHEET_A)
        self.assertEqual(app.single_form_workbook(changed, "13h", WA_GROUP), SHEET_B)

    def test_followup_buttons_and_adding_another_keep_the_invitation_workbook(self):
        config = app.save_config({
            "telegram_bot_token": "42:test",
            "slots": {
                "13h": {"send_time": "13:00", "send_channel": "telegram",
                        "telegram_recipients": [TG_GROUP], "urls": [SHEET_B]},
                "21h30": {"send_time": "18:00", "send_channel": "both",
                          "telegram_recipients": [TG_GROUP], "team_sheets": {"1": SHEET_A},
                          "equipes": {"1": {"chat_id": TG_GROUP, "whatsapp_group_jid": WA_GROUP}}},
            },
        })
        user = {"id": 42, "first_name": "Test"}
        chat = {"id": TG_GROUP, "type": "supergroup"}
        key = (TG_GROUP, "42")
        with patch.object(app, "telegram_api", return_value={"message_id": 7}) as api, patch.object(
            app, "saved_user_language", return_value="fr"
        ):
            app.send_telegram_slot_message(config, "13h", TG_GROUP, None)
            earlier = api.call_args.args[2]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            invitation_day = (date.today() - timedelta(days=1)).isoformat()
            app.send_telegram_slot_message(config, "21h30", TG_GROUP, None, invitation_date=invitation_day)
            invitation = api.call_args.args[2]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            self.assertNotEqual(earlier, invitation)
            config["slots"]["21h30"]["team_sheets"]["1"] = SHEET_B
            app.handle_telegram_update(config, {"callback_query": {
                "id": "test-invite", "from": user, "data": invitation,
                "message": {"chat": chat, "message_id": 7},
            }})
            state = app.FORM_STATES[key]
            self.assertEqual((state["slot"], state["source_workbook_id"]), ("21h30", SHEET_A))
            self.assertEqual(state["invitation_date"], invitation_day)
            app.send_more_question(config, TG_GROUP, user, True, slot="21h30", workbooks=[SHEET_A], equipe="1",
                                   invitation_date=invitation_day)
            add_more = api.call_args.args[2]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            app.handle_telegram_update(config, {"callback_query": {
                "id": "test-more", "from": user, "data": add_more, "message": {"chat": chat, "message_id": 7},
            }})
            state = app.FORM_STATES[key]
            self.assertEqual((state["slot"], state["source_workbook_id"], state["_step"]), ("21h30", SHEET_A, "seance"))
            self.assertEqual(state["invitation_date"], invitation_day)

    def test_whatsapp_resume_survives_restart_and_keeps_original_sheet(self):
        config = app.save_config({"slots": {"21h30": {
            "send_time": "18:00", "team_sheets": {"1": SHEET_A}, "equipes": {"1": {"whatsapp_group_jid": WA_GROUP}},
        }}})
        poll = "test-audit"
        invitation_day = date.today() - timedelta(days=1)
        queue = [{"chat_id": WA_GROUP, "text": None, "equipe": "1", "poll_id": poll}]
        self.assertEqual(app.deliver_slot_queue(config, "21h30", "whatsapp", queue,
                                                delivery_day=invitation_day.isoformat()), [])
        config["slots"]["21h30"]["team_sheets"]["1"] = SHEET_B
        app.atomic_write_json(app.CONFIG_PATH, config)
        voter = {"chat_id": WA_GROUP, "sender_jid": "123456789@s.whatsapp.net", "sender_name": "Test"}
        vote = {**voter, "poll_id": poll, "poll_choice": "yes"}
        key = (WA_GROUP, "123456789")
        with patch.object(app, "telegram_api", REAL_TELEGRAM_API):
            app.handle_whatsapp_event({**vote, "message_id": "first-vote"})
            self.assertEqual(app.FORM_STATES[key]["source_workbook_id"], SHEET_A)
            app.FORM_STATES.clear()
            app.WHATSAPP_BUTTONS.clear()
            app.restore_form_progress()
            self.sent.clear()
            app.handle_whatsapp_event({**vote, "message_id": "repeat-after-restart"})
            self.assertEqual(len(self.sent), 1)
            self.assertIn("Quelle séance", self.sent[-1][2])
            app.FORM_STATES.clear()
            app.WHATSAPP_BUTTONS.clear()
            app.restore_form_progress()
            app.handle_whatsapp_event({**voter, "text": "3", "message_id": "reply-after-restart"})
            state = app.FORM_STATES[key]
            self.assertEqual((state["slot"], state["source_workbook_id"], state["seance"], state["_step"]),
                             ("21h30", SHEET_A, "3", "wave"))
            self.assertEqual(state["invitation_date"], invitation_day.isoformat())
            app.handle_whatsapp_event({**voter, "text": invitation_day.strftime("%d/%m/%Y"), "message_id": "wave-date"})
            with patch.object(app, "finish_submission", return_value=(True, None)):
                app.handle_whatsapp_event({**voter, "text": "Anne\n0600000000", "message_id": "form-details"})
            record, = app.load_submissions()
            self.assertEqual(record["submitted_at"][:10], date.today().isoformat())
            self.assertEqual(record["source_workbook_id"], SHEET_A)
            self.assertEqual(app.target_date_for_submission(record), invitation_day - timedelta(days=2))
            self.assertEqual(app.attendance_due_at(record), datetime.combine(date.today(), datetime.min.time()))
            self.assertEqual(app.submission_day(record), invitation_day)
            self.assertEqual(app.FORM_STATES[key]["_more"]["invitation_date"], invitation_day.isoformat())

    def test_automatic_reports_run_with_link_timers_off_and_recover_older_retry(self):
        self.configure("whatsapp")
        config = app.save_config({"automatic_reports_enabled": True})
        self.assertTrue(app.scheduler_needed(config))
        self.assertTrue(all(not slot["enabled"] for slot in config["slots"].values()))
        with (
            patch.object(app, "send_due_reports", side_effect=lambda *args: app.STOP_EVENT.set()) as reports,
            patch.object(app, "run_attendance_jobs") as attendance,
            patch.object(app, "_send_scheduled_messages") as links,
        ):
            app.worker_loop()
        reports.assert_called_once()
        attendance.assert_not_called()
        links.assert_not_called()
        app.STOP_EVENT.clear()
        now = datetime(2026, 12, 6, 17)
        key = f"session:{WA_GROUP}:13h"
        app.save_task_runs({key: "2026-12-03", f"retry:{key}": {"target": "2026-12-04", "next_retry_at": 0}})
        base = {"chat_id": WA_GROUP, "slot": "13h", "name": "Test"}
        records = [
            {**base, "id": "old", "submitted_at": "2026-12-04 13:15:00", "participant_name": "Old"},
            {**base, "id": "unverified", "submitted_at": "2026-12-06 13:15:00", "participant_name": "Pending"},
            {**base, "id": "verified", "submitted_at": "2026-12-06 13:20:00",
             "participant_name": "Confirmed", "backfilled": True},
        ]
        def update(submission_id, **changes):
            return {**next(record for record in records if record["id"] == submission_id), **changes}
        with (
            patch.object(app, "load_submissions", return_value=records),
            patch.object(app, "read_attendance", return_value={"attendance": "45 mins"}),
            patch.object(app, "update_submission", side_effect=update),
        ):
            app.send_due_reports(config, now)
        report = self.sent[-1][2]
        self.assertIn("Pending — À vérifier", report)
        self.assertIn("Confirmed — 45 min", report)
        self.assertNotIn("Old", report)
        self.assertIn("Old — À vérifier", self.sent[0][2])
        self.assertEqual(len(self.sent), 2)
        sent = app.load_task_runs()
        older = app.report_key("whatsapp", WA_GROUP, "session", "13h", date(2026, 12, 4), "")
        latest = app.report_key("whatsapp", WA_GROUP, "session", "13h", date(2026, 12, 6), "")
        self.assertEqual(sent[older]["sent_ids"], ["old"])
        self.assertEqual(sent[latest]["sent_ids"], ["unverified", "verified"])

    def test_followup_poll_and_quoted_text_keep_original_slot_without_starting_twice(self):
        config = self.group_config()
        config = app.save_config({"bot_language": "zh", "slots": {"13h": {
            "urls": [SHEET_A], "recipients": [WA_OTHER], "send_time": "13:00",
        }}})
        queue = app.build_slot_delivery_queue("18h", {"whatsapp": [WA_OTHER]}, ["18h preview"])
        self.assertEqual(app.deliver_slot_queue(config, "18h", "whatsapp", queue), [])
        self.assertIn("Souhaitez-vous enregistrer une personne", self.sent[-1][2])
        poll_id = queue[-1]["message_id"]
        second = app.build_slot_delivery_queue("13h", {"whatsapp": [WA_OTHER]}, ["13h preview"])
        self.assertEqual(app.deliver_slot_queue(config, "13h", "whatsapp", second), [])
        self.sent.clear()

        voter = {"chat_id": WA_OTHER, "sender_jid": "123456789@s.whatsapp.net", "sender_name": "Example"}
        vote = {**voter, "poll_id": poll_id, "message_id": "vote-1"}
        state_key = (WA_OTHER, "123456789")
        with patch.object(app, "telegram_api", REAL_TELEGRAM_API):
            app.handle_whatsapp_event({**vote, "poll_choice": "no"})
            app.handle_whatsapp_event({**vote, "chat_id": WA_GROUP, "poll_choice": "yes"})
            self.assertEqual(self.sent, [])
            app.handle_whatsapp_event({**vote, "poll_choice": "yes", "message_id": "vote-2"})
            self.assertEqual(app.FORM_STATES[state_key]["slot"], "18h")
            self.assertEqual(app.FORM_STATES[state_key]["_step"], "equipe")
            self.assertEqual(len(self.sent), 1)
            self.assertIn("Quel est votre groupe", self.sent[0][2])
            app.handle_whatsapp_event({**voter, "text": "1", "message_id": "team"})
            self.assertEqual(app.FORM_STATES[state_key]["slot"], "18h")
            self.assertEqual(app.FORM_STATES[state_key]["_step"], "seance")

            app.FORM_STATES.clear()
            app.WHATSAPP_BUTTONS.clear()
            self.sent.clear()
            app.handle_whatsapp_event({**vote, "poll_choice": "yes", "message_id": "vote-after-restart"})
            app.handle_whatsapp_event({**voter, "text": "Oui", "reply_to_message_id": poll_id})
            self.assertEqual(self.sent, [])
            second_voter = {**voter, "sender_jid": "987654321@s.whatsapp.net", "text": "Oui"}
            app.handle_whatsapp_event(second_voter)
            self.assertNotIn((WA_OTHER, "987654321"), app.FORM_STATES)
            app.handle_whatsapp_event({**second_voter, "reply_to_message_id": second[-1]["message_id"]})
            self.assertEqual(app.FORM_STATES[(WA_OTHER, "987654321")]["slot"], "13h")
            self.assertEqual(len(self.sent), 1)

    def test_whatsapp_start_and_language_command_use_french_for_an_existing_chinese_user(self):
        config = self.group_config()
        app.save_config({"bot_language": "zh"})
        app.save_user_language({**config, "_channel": "whatsapp", "_whatsapp_account": "test-account"}, 123456789, "zh")
        user = {"chat_id": WA_OTHER, "sender_jid": "123456789@s.whatsapp.net", "sender_name": "Example"}
        with patch.object(app, "telegram_api", REAL_TELEGRAM_API):
            app.handle_whatsapp_event({**user, "text": "/start", "message_id": "start"})
            self.assertEqual(app.FORM_STATES[(WA_OTHER, "123456789")]["_step"], "equipe")
            self.assertIn("Quel est votre groupe", self.sent[-1][2])
            app.handle_whatsapp_event({**user, "text": "/language", "message_id": "language"})
            self.assertIn("Le formulaire est en français", self.sent[-1][2])
            self.assertNotIn("Choisissez votre langue", self.sent[-1][2])

    def test_whatsapp_poll_uses_the_same_group_team_for_13h_and_18h(self):
        self.group_config()
        common = {"urls": [SHEET_A], "send_time": "13:00"}
        app.save_config({"whatsapp_group_teams": {WA_GROUP: "2"}, "slots": {
            "13h": {**common, "recipients": [WA_GROUP]},
            "18h": {**common, "recipients": [WA_GROUP, WA_OTHER]},
            "21h30": {"send_time": "21:30", "team_sheets": {"3": SHEET_A},
                      "equipes": {"3": {"whatsapp_group_jid": WA_OTHER}}},
        }})
        config = app.load_config()
        self.assertEqual(config["whatsapp_group_teams"], {WA_GROUP: "2"})
        self.assertEqual(app.slot_whatsapp_recipients(config, "13h"), [WA_GROUP])
        self.assertEqual(app.slot_whatsapp_recipients(config, "21h30"), [WA_OTHER])
        scenarios = [
            ("13h", WA_GROUP, "2", "seance"),
            ("18h", WA_GROUP, "2", "seance"),
            ("18h", WA_OTHER, None, "equipe"),
            ("21h30", WA_OTHER, "3", "seance"),
        ]
        with patch.object(app, "telegram_api", REAL_TELEGRAM_API):
            for index, (slot, chat, equipe, step) in enumerate(scenarios, start=1):
                with self.subTest(slot=slot, chat=chat):
                    queue = app.build_slot_delivery_queue(slot, {"whatsapp": [chat]}, ["Preview"])
                    self.assertEqual(app.deliver_slot_queue(config, slot, "whatsapp", queue), [])
                    self.sent.clear()
                    app.handle_whatsapp_event({
                        "chat_id": chat, "sender_jid": f"{index}@s.whatsapp.net",
                        "poll_id": queue[-1]["message_id"], "poll_choice": "yes", "message_id": f"vote-{index}",
                    })
                    state = app.FORM_STATES[(chat, str(index))]
                    self.assertEqual((state["slot"], state.get("equipe"), state["_step"]), (slot, equipe, step))
                    self.assertEqual(len(self.sent), 1)
                    self.assertIn("Quelle séance" if equipe else "Quel est votre groupe", self.sent[0][2])
        config = app.save_config({"whatsapp_group_teams": {WA_OTHER: "7"}})
        self.assertEqual(app.equipe_for_chat_id(config, WA_OTHER, "21h30"), "3")

    def test_whatsapp_numeric_reply_and_typed_date_continue_the_same_form(self):
        config = self.group_config()
        config = app.save_config({"whatsapp_group_teams": {WA_OTHER: "1"}})
        queue = app.build_slot_delivery_queue("18h", {"whatsapp": [WA_OTHER]}, ["18h preview"])
        self.assertEqual(app.deliver_slot_queue(config, "18h", "whatsapp", queue), [])
        self.sent.clear()

        lid = "123456789@lid"
        phone = "987654321@s.whatsapp.net"
        key = (WA_OTHER, "123456789")
        with patch.object(app, "telegram_api", REAL_TELEGRAM_API):
            app.handle_whatsapp_event({
                "chat_id": WA_OTHER, "sender_jid": lid, "sender_name": "Example",
                "poll_id": queue[-1]["message_id"], "poll_choice": "yes", "message_id": "vote",
            })
            self.assertEqual(app.FORM_STATES[key]["_step"], "seance")
            self.assertIn("numéro de *1 à 8*", self.sent[-1][2])
            self.assertNotIn("1. 1", self.sent[-1][2])
            reply = {"chat_id": WA_OTHER, "sender_jid": phone, "sender_aliases": [lid], "sender_name": "Example"}
            app.handle_whatsapp_event({**reply, "message_id": "choose-session", "text": "3"})
            self.assertEqual(app.FORM_STATES[key]["seance"], "3")
            self.assertEqual(app.FORM_STATES[key]["_step"], "wave")
            self.assertIn("JJ/MM/AAAA", self.sent[-1][2])
            self.assertNotIn("Mois précédent", self.sent[-1][2])
            app.handle_whatsapp_event({**reply, "message_id": "invalid-date", "text": "31/02/2026"})
            self.assertEqual(app.FORM_STATES[key]["_step"], "wave")
            today = date.today()
            app.handle_whatsapp_event({**reply, "message_id": "choose-date", "text": today.strftime("%d/%m/%Y")})
            state = app.FORM_STATES[key]
            self.assertEqual((state["wave_date"], state["_step"]), (today.isoformat(), "form"))
            self.assertIn("Nom de la personne", self.sent[-1][2])

    def test_whatsapp_confirmation_spaces_the_last_question_without_blank_lines_around_choices(self):
        config = {**self.group_config(), "_channel": "whatsapp"}
        user = {"id": 123, "first_name": "Example"}
        link = "https://chat.whatsapp.com/example"
        with patch.object(app, "telegram_api", REAL_TELEGRAM_API), patch.object(app.WHATSAPP_CHANNEL, "active", True, create=True):
            app.send_more_question(config, WA_OTHER, user, True, {
                "slot": "18h", "seance": "3", "marker_links": [link],
            })
        self.assertTrue(self.sent[-1][2].endswith(
            f"{link}\n\nSouhaitez-vous ajouter une autre personne ?\n1) Oui\n2) Non"
        ))
        self.assertTrue(app._whatsapp_button_action(WA_OTHER, 123, "1").startswith("more_yes|"))
        self.assertTrue(app._whatsapp_button_action(WA_OTHER, 123, "Non").startswith("more_no|"))

    def test_legacy_group_team_migration_and_resolution(self):
        app.atomic_write_json(app.CONFIG_PATH, {"slots": {
            "13h": {"recipients": [WA_GROUP, WA_OTHER], "group_teams": {WA_GROUP: "2", WA_OTHER: "5"}},
            "18h": {"recipients": [WA_GROUP], "group_teams": {WA_GROUP: "4"}},
        }})
        config = app.load_config()
        self.assertEqual(config["whatsapp_group_teams"], {WA_GROUP: ["2", "4"], WA_OTHER: "5"})
        self.assertIsNone(app.equipe_for_chat_id(config, WA_GROUP, "13h"))
        self.assertIsNone(app.equipe_for_chat_id(config, WA_GROUP, "18h"))
        self.assertEqual(app.equipe_for_chat_id(config, WA_OTHER, "13h"), "5")
        app.save_config({"days": 7})
        self.assertEqual(app.load_config()["whatsapp_group_teams"][WA_GROUP], ["2", "4"])
        config = app.save_config({"whatsapp_group_teams": {WA_GROUP: "4"}})
        self.assertEqual(config["whatsapp_group_teams"], {WA_GROUP: "4", WA_OTHER: "5"})
        self.assertEqual(app.equipe_for_chat_id(config, WA_GROUP, "13h"), "4")
        self.assertEqual(app.equipe_for_chat_id(config, WA_GROUP, "18h"), "4")
        self.assertNotIn("group_teams", app.load_config()["slots"]["13h"])
        app.save_config({"whatsapp_group_teams": {WA_GROUP: ""}})
        self.assertEqual(app.load_config()["whatsapp_group_teams"], {WA_OTHER: "5"})

    def test_followup_retry_reuses_persisted_message_id(self):
        config = self.group_config()
        queue = [{"channel": "whatsapp", "chat_id": WA_OTHER, "text": None, "sent": False}]
        self.send_to_whatsapp = False
        self.assertTrue(app.deliver_slot_queue(config, "18h", "whatsapp", queue))
        poll_id = queue[0]["poll_id"]
        self.assertFalse(app.load_whatsapp_followups()[poll_id]["published"])
        self.send_to_whatsapp = True
        self.assertEqual(app.deliver_slot_queue(config, "18h", "whatsapp", queue), [])
        self.assertEqual(queue[0]["message_id"], poll_id)
        self.assertTrue(app.load_whatsapp_followups()[poll_id]["published"])

    def test_21h30_empty_sheet_retries_without_resending_other_group(self):
        config = app.save_config({"slots": {"21h30": {"send_time": "18:00",
            "equipes": {"1": {"whatsapp_group_jid": WA_GROUP}, "2": {"whatsapp_group_jid": WA_OTHER}},
            "team_sheets": {"1": SHEET_A, "2": SHEET_B}}}})
        target = date.today().isoformat()
        key = "delivery:send:21h30"
        with patch.object(app, "scan_one_sheet", side_effect=lambda url, *args: [] if url == SHEET_B else self.sample(url)):
            with self.assertRaises(RuntimeError):
                app._send_scheduled_messages(config, "21h30", target, {"target": target})
        saved = app.load_task_runs()[key]
        self.assertEqual(saved["waiting"], [WA_OTHER])
        with patch.object(app, "scan_one_sheet", side_effect=self.sample):
            self.assertTrue(app._send_scheduled_messages(config, "21h30", target, saved))
        self.assertEqual([chat for _, chat, _ in self.sent], [WA_GROUP, WA_GROUP, WA_OTHER, WA_OTHER])

    def test_group_sheet_lookup_and_pinned_origin(self):
        config = self.group_config()
        day = date.today()
        def metadata(url):
            self.assertTrue(SHEET_A in url or SHEET_B in url)
            return {"sheets": [{"properties": {"sheetId": 15, "title": f"{day.month}/{day.day}",
                                               "gridProperties": {"rowCount": 20, "columnCount": 50}}}]}
        with patch.object(app, "google_get", side_effect=metadata) as get:
            self.assertEqual(app.find_backfill_sheet(config, "18h", day, chat_id=WA_OTHER)["spreadsheet_id"], SHEET_A)
            record = {"slot": "18h", "chat_id": WA_GROUP, "target_date": day.isoformat(),
                      "target_spreadsheet_id": SHEET_B, "target_sheet_id": 15}
            self.assertEqual(app.submission_sheet(record, config, require_origin=True)["spreadsheet_id"], SHEET_B)
            self.assertIn(SHEET_B, get.call_args.args[0])

    def test_tab_dates_in_names(self):
        today = date(2026, 12, 6)
        examples = {
            "🌳 Atelier Nord&报名&12/2": date(2026, 12, 2),
            "🌳 Réunion Est&签到&12/3": date(2026, 12, 3),
            "🌳 Atelier de langue&报名&12/4": date(2026, 12, 4),
            "🌳 Atelier Sud&签到&12/5": date(2026, 12, 5),
            "🌳 Atelier Ouest&报名&12/6": today,
            "12/6": today,
            "12-6": today,
            "2026/12/6": today,
            "第 2 组 2025-12-6（已完成）": date(2025, 12, 6),
            "日期 12/6（已完成）": today,
            "日期 12/32（无效）": None,
            "日期 2026/02/29（无效）": None,
            "日期 12/5 至 12/6": None,
            "最近记录": None,
        }
        for title, expected in examples.items():
            with self.subTest(title=title):
                self.assertEqual(app.parse_tab_date(title, today), expected)
        self.assertEqual(app.parse_tab_date("12/31 组", date(2027, 1, 1)), date(2026, 12, 31))

    def test_scan_and_backfill_resolve_the_same_named_tab(self):
        config = self.group_config()
        target = date(2026, 12, 6)
        title = "🌳 L'atelier&报名&12/6（已完成）"
        properties = {"title": title, "sheetId": 15, "gridProperties": {"rowCount": 20, "columnCount": 50}}
        metadata = {"sheets": [{"properties": properties}, {"properties": {"title": "🌳 Atelier Nord&报名&12/2"}}]}
        lesson_link = "https://chat.whatsapp.com/example"
        quoted_title = title.replace("'", "''")

        def google_get(url):
            self.assertIn(SHEET_A, url)
            query = parse_qs(urlsplit(url).query)
            if "ranges" not in query:
                return metadata
            self.assertEqual(query["ranges"], [f"'{quoted_title}'!L:L", f"'{quoted_title}'!O:O"])
            return {"sheets": [{"properties": properties, "data": [
                {"startColumn": 11, "rowData": [{"values": [{"formattedValue": "WSP1", "hyperlink": lesson_link}]}]},
            ]}]}

        with patch.object(app, "google_get", side_effect=google_get):
            items = app.scan_sheet(config, {"18h"}, target, chat_id=WA_OTHER)
            self.assertEqual([(item["sheet"], item["_date"], item["marker_links"]) for item in items],
                             [(title, target.isoformat(), [lesson_link])])
            tab = app.find_backfill_sheet(config, "18h", target, chat_id=WA_OTHER)
            self.assertEqual((tab["title"], tab["sheet_id"]), (title, 15))

    def test_duplicate_tab_dates_are_reported_before_reading_or_writing(self):
        config = self.group_config()
        target = date(2026, 12, 6)
        metadata = {"sheets": [
            {"properties": {"title": "12/6", "sheetId": 10}},
            {"properties": {"title": "🌳 Atelier Ouest&报名&12/6", "sheetId": 11}},
        ]}
        with patch.object(app, "google_get", return_value=metadata) as google_get:
            with self.assertRaisesRegex(ValueError, "找到多个 12/6 日期分表"):
                app.scan_sheet(config, {"18h"}, target, chat_id=WA_OTHER)
            with self.assertRaisesRegex(ValueError, "找到多个 12/6 日期分表"):
                app.find_backfill_sheet(config, "18h", target, chat_id=WA_OTHER)
            self.assertEqual(google_get.call_count, 2)

    def test_call_link_limit_is_saved_and_used_by_scans_and_replies(self):
        config = app.save_config({"slots": {"13h": {
            "send_time": "13:00", "recipients": [WA_GROUP], "urls": [SHEET_A],
        }}})
        connection = self.start_api()
        today = date.today()
        title = f"{today.month}/{today.day}"
        group_link = "https://chat.whatsapp.com/test-group"
        links = [f"https://call.whatsapp.com/voice/example-{number}" for number in range(1, 7)]
        properties = {"title": title}
        note_rows = [
            {"values": [{"formattedValue": f"{number}-WSP通话链接", "note": links[number - 1]}]}
            for number in (6, 2, 1, 4, 3, 5)
        ]
        note_rows.append({"values": [{"formattedValue": "7-WSP通话链接", "note": links[0]}]})

        def fake_sheet_api(url):
            sheet = {"properties": properties}
            if "includeGridData" in url:
                sheet["data"] = [
                    {"startColumn": 11, "rowData": [{"values": [{"formattedValue": "WSP1", "hyperlink": group_link}]}]},
                    {"startColumn": 14, "rowData": note_rows},
                ]
            return {"sheets": [sheet]}

        with patch.object(app, "google_get", side_effect=fake_sheet_api):
            self.assertEqual(config["call_link_count"], 3)
            default_preview = app.run_scan(config, {"13h"})
            self.assertEqual(default_preview["results"][0]["links"], links[:3])
            self.assertNotIn(links[3], default_preview["previews"]["13h"])
            self.request_api(connection, "POST", "/api/config", {"call_link_count": 5})
            saved = app.load_config()
            self.assertEqual(saved["call_link_count"], 5)
            self.request_api(connection, "POST", "/api/config", {"call_link_count": 0}, status=400)
            self.assertEqual(app.load_config()["call_link_count"], 5)
            with self.assertRaisesRegex(ValueError, "预览已失效"):
                app.send_slot_manually(saved, "13h", preview_id=default_preview["preview_ids"]["13h"])
            preview = app.run_scan(saved, {"13h"})
            item = preview["results"][0]
            self.assertEqual(item["links"], links[:5])
            self.assertIn(links[4], preview["previews"]["13h"])
            self.assertNotIn(links[5], preview["previews"]["13h"])
            app.send_slot_manually(saved, "13h", preview_id=preview["preview_ids"]["13h"])
            self.assertIn(links[4], self.sent[0][2])
            self.assertTrue(app.answer_seance_link(saved, WA_GROUP, {"id": 10}, 1))
            self.assertIn(links[4], self.sent[-1][2])
            self.assertIn(group_link, self.sent[-1][2])
            with patch.object(app, "_send_personal_form_message") as reply:
                app.send_more_question(saved, WA_GROUP, {"id": 10}, True, item)
                self.assertIn(links[4], reply.call_args.args[3]["text"])
                self.assertNotIn(links[5], reply.call_args.args[3]["text"])
            smaller = app.save_config({"call_link_count": 1})
            self.assertEqual(app.scan_sheet(smaller, {"13h"})[0]["links"], links[:1])

    def test_reports_use_only_the_configured_groups_own_records(self):
        config = self.group_config(both=True)
        day = date.today().isoformat()
        records = [{"chat_id": chat, "slot": slot, "submitted_at": day + " 18:00:00", "name": label}
                   for chat, slot, label in ((WA_GROUP, "18h", "A"), (WA_OTHER, "18h", "B"),
                                             (TG_GROUP, "18h", "C"), (WA_GROUP, "13h", "exclude"))]
        with patch.object(app, "load_submissions", return_value=records), patch.object(app, "refresh_report_attendance"), \
                patch.object(app, "session_report", side_effect=lambda rows, *_: ",".join(row["name"] for row in rows)):
            self.assertEqual(app.send_manual_report("session", "18h", day, config)["group_count"], 3)
        self.assertEqual(self.sent, [("whatsapp", WA_GROUP, "A"), ("whatsapp", WA_OTHER, "B"), ("telegram", TG_GROUP, "C")])

    def test_manual_and_scheduled_share_team_receipts_for_all_report_types(self):
        config = app.save_config({
            "telegram_bot_token": "42:test",
            "slots": {"21h30": {"send_time": "21:30", "send_channel": "both",
                "telegram_recipients": [TG_GROUP],
                "equipes": {"1": {"whatsapp_group_jid": WA_GROUP, "chat_id": TG_GROUP},
                            "2": {"whatsapp_group_jid": WA_GROUP}},
                "team_sheets": {"1": SHEET_A, "2": SHEET_B}}},
        })
        day = "2026-12-06"
        app.write_submissions([
            {"id": team + chat, "chat_id": chat, "slot": "21h30", "equipe": team,
             "invitation_date": day, "submitted_at": "2026-12-07 00:05:00",
             "name": name, "participant_name": name}
            for team, chat, name in (("1", WA_GROUP, "Alpha"), ("2", WA_GROUP, "Bravo"),
                                     ("1", TG_GROUP, "Charlie"))
        ])
        with patch.object(app, "refresh_report_attendance"):
            previews = app.send_manual_report("session", "21h30", day, config, preview=True)["previews"]
            self.assertEqual(len(previews), 3)
            for group, person, other in (("A", "Alpha", "Bravo"), ("B", "Bravo", "Alpha")):
                body = next(item["text"] for item in previews if person in item["text"])
                self.assertIn(f"— {group} — 06/12", body)
                self.assertNotIn(other, body)
            self.assertEqual(app.send_manual_report("session", "21h30", day, config)["group_count"], 3)
            self.sent.clear()
            app.send_due_reports(config, datetime(2026, 12, 7, 0, 41))
            self.assertEqual(len(self.sent), 6)  # Daily and weekly, each with the same three destinations/teams.
            for kind in ("session", "daily", "weekly"):
                slot = "21h30" if kind == "session" else ""
                result = app.send_manual_report(kind, slot, day, config)
                self.assertEqual((result["group_count"], result["already_sent_count"]), (0, 3))
                self.assertEqual(app.send_manual_report(kind, slot, day, config, preview=True)["previews"], [])
            app.send_due_reports(config, datetime(2026, 12, 7, 0, 55))
            self.assertEqual(len(self.sent), 6)
            for channel, chat, body in self.sent:
                if channel == "whatsapp" and chat == WA_GROUP:
                    self.assertNotEqual("Alpha" in body, "Bravo" in body)
                    self.assertNotIn("Charlie", body)

    def test_missed_reports_retry_per_date_without_blocking_a_later_date(self):
        config = self.configure("whatsapp")
        app.save_task_runs({f"session:{WA_GROUP}:13h": "2026-12-02",
                            f"daily:{WA_GROUP}": "2026-12-05", f"weekly:{WA_GROUP}": "2026-11-29"})
        app.write_submissions([
            {"id": str(day), "chat_id": WA_GROUP, "slot": "13h", "name": "Test",
             "participant_name": f"Part-{day}", "submitted_at": f"2026-12-0{day} 13:15:00"}
            for day in (2, 3, 5, 6)
        ])
        now = datetime(2026, 12, 6, 17)
        sent = app.send_group_report

        def send(*args, **kwargs):
            if "Part-3" in args[3]:
                raise RuntimeError("Simulated outage")
            return sent(*args, **kwargs)

        with patch.object(app, "refresh_report_attendance"):
            with patch.object(app, "send_group_report", side_effect=send):
                app.send_due_reports(config, now)
            self.assertEqual(len(self.sent), 2)
            self.assertTrue(all(any(f"Part-{day}" in body for _, _, body in self.sent) for day in (5, 6)))
            app.send_due_reports(config, now)
            self.assertEqual(len(self.sent), 2)
            key = app.report_key("whatsapp", WA_GROUP, "session", "13h", date(2026, 12, 3), "")
            retry_at = app.load_task_runs()[key]["retry"]["next_retry_at"]
            with patch.object(app.time, "time", return_value=retry_at + 1):
                app.send_due_reports(config, now)
            self.assertEqual(len(self.sent), 3)
            self.assertIn("Part-3", self.sent[-1][2])
            self.assertTrue(all("Part-2" not in body for _, _, body in self.sent))

    def test_midnight_reply_supplements_an_already_sent_daily_report_once(self):
        config = app.save_config({"slots": {"21h30": {
            "send_time": "21:30", "team_sheets": {"1": SHEET_A}, "equipes": {"1": {"whatsapp_group_jid": WA_GROUP}},
        }}})
        record = {"chat_id": WA_GROUP, "slot": "21h30", "equipe": "1", "invitation_date": "2026-12-06"}
        earlier = {**record, "id": "early", "submitted_at": "2026-12-06 23:00:00", "name": "Earlier"}
        later = {**record, "id": "late", "submitted_at": "2026-12-07 00:05:00", "name": "Later"}
        with patch.object(app, "refresh_report_attendance"):
            app.write_submissions([earlier])
            app.send_due_reports(config, datetime(2026, 12, 7, 0, 0))
            self.assertEqual(len(self.sent), 1)
            app.write_submissions([earlier, later])
            app.send_due_reports(config, datetime(2026, 12, 7, 0, 6))
            self.assertEqual(len(self.sent), 2)
            supplement = self.sent[-1][2]
            self.assertIn("Complément au rapport", supplement)
            self.assertIn("06/12", supplement)
            self.assertIn("Later", supplement)
            self.assertNotIn("Earlier", supplement)
            app.send_due_reports(config, datetime(2026, 12, 7, 0, 7))
            self.assertEqual(len(self.sent), 2)
            self.assertEqual(app.send_manual_report("daily", report_date="2026-12-06",
                                                    config=config)["already_sent_count"], 1)

    def test_outbound_vocabulary_hides_source_details_and_restores_private_report_terms(self):
        self.group_config(both=True)
        config = app.save_config({"whatsapp_group_teams": {WA_GROUP: "1"}})
        connection = self.start_api()
        today = date.today()
        item = {"_date": today.isoformat(), "marker": "PRIVATE-SHEET-TITLE",
                "equipe": "1", "marker_links": ["https://example.test/registration"]}
        neutral = app.slot_link_messages(config, "18h", [item])[0]
        self.assertIn("Lien du groupe : https://example.test/registration", neutral)
        self.assertNotIn("PRIVATE-SHEET-TITLE", neutral)
        self.assertNotIn("Groupe A", neutral)
        self.assertIn("une personne", app.whatsapp_followup_prompt("18h"))
        row = {"chat_id": WA_GROUP, "slot": "18h", "equipe": "1", "submitted_at": today.isoformat() + " 18:00:00",
               "name": "Example", "participant_name": "Anne", "attendance": "PRIVATE-ATTENDANCE-CELL"}
        parameters = {"report_date": today.isoformat(), "slot": "18h", "preview": True}
        with patch.object(app, "load_submissions", return_value=[row]), patch.object(app, "refresh_report_attendance") as refresh:
            neutral_report = self.request_api(connection, "POST", "/api/report", {**parameters, "kind": "session"})
            self.assertNotIn(WA_GROUP, neutral_report["previews"][0]["destination"])
            self.assertNotIn("PRIVATE-ATTENDANCE-CELL", neutral_report["previews"][0]["text"])
            self.assertNotIn("Groupe A", neutral_report["previews"][0]["text"])
            self.assertEqual(self.sent, [])
            refresh.assert_not_called()

            private = {"fr": {"participant": "candidate", "group": "Section", "session_report": "Rapport spécial",
                              "daily_report": "Bilan quotidien", "weekly_report": "Bilan hebdomadaire",
                              "report_registered": "Demandes", "report_attended": "Validations"},
                       "group_aliases": {"1": "Nord"}, "presentation": {"show_group_labels": True}}
            self.request_api(connection, "POST", "/api/terminology", private)
            for kind, title in (("session", "Rapport spécial"), ("daily", "Bilan quotidien"), ("weekly", "Bilan hebdomadaire")):
                report = self.request_api(connection, "POST", "/api/report", {**parameters, "kind": kind})
                self.assertIn(title, report["previews"][0]["text"])
                self.assertIn("Section Nord", report["previews"][0]["text"])
                self.assertIn("Demandes", report["previews"][0]["text"])
                self.assertIn("Validations", report["previews"][0]["text"])
            self.assertEqual(self.sent, [])
            refresh.assert_not_called()
        self.assertIn("une candidate", app.whatsapp_followup_prompt("18h"))
        self.assertIn("Nom de la candidate", app.form_template(config))
        self.assertEqual(app.parse_form_response("Nom de la candidate : Anne\nSon numéro : 0600000000", config)["participant_name"], "Anne")
        self.assertNotIn("PRIVATE-SHEET-TITLE", app.slot_link_messages(config, "18h", [item])[0])

    def test_21h30_dedicated_table_link_after_numbered_team_submission(self):
        config = app.save_config({"slots": {"21h30": {"team_sheets": {"3": SHEET_A}, "send_time": "18:00",
            "equipes": {"3": {"whatsapp_group_jid": WA_GROUP}}}}})
        record = {"slot": "21h30", "chat_id": WA_GROUP, "seance": "1", "equipe": "3",
                  "submitted_at": date.today().isoformat() + " 18:00:00"}
        with patch.object(app, "scan_one_sheet", side_effect=self.sample):
            self.assertEqual(app.submission_link_item(config, record)["workbook"], SHEET_A)

    def test_same_day_backups_keep_separate_submissions(self):
        path = app.CONFIG_PATH.with_name("submissions.json")
        with patch.multiple(app, RUNTIME_DIR=path.parent, SUBMISSIONS_PATH=path):
            app.write_submissions([{"id": "early"}])
            daily = app.run_data_backup("daily")
            app.write_submissions([{"id": "late"}])
            manual = app.run_data_backup("manual")
            self.assertNotEqual(daily["id"], manual["id"])
            app.restore_data_backup(daily["id"])
            self.assertEqual(app.load_submissions(), [{"id": "early"}])
            self.assertEqual(len(app.list_data_backups()), 3)

    def test_old_submissions_and_backups_keep_names_after_upgrade(self):
        path = app.CONFIG_PATH.with_name("submissions.json")
        fingerprint = app.label_fingerprint
        with patch.multiple(app, RUNTIME_DIR=path.parent, SUBMISSIONS_PATH=path), patch.object(
            app, "label_fingerprint",
            side_effect=lambda key: "c3792d9b3285564b" if key == "old_name" else fingerprint(key),
        ):
            old = {"id": "early", "old_name": "Anne", "phone": "0600000000"}
            current = {"id": "early", "participant_name": "Anne", "phone": "0600000000"}
            app.atomic_write_json(path, [old])
            self.assertEqual(app.load_submissions(), [current])
            snapshot = app.run_data_backup("manual")
            app.write_submissions([])
            app.restore_data_backup(snapshot["id"])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), [current])

    def test_default_history_and_reports_mask_old_labels_but_keep_the_original_record(self):
        old_labels = ("旧称", "Anciennom")
        old_text = f"{' · '.join(old_labels)} https://chat.whatsapp.com/example"
        with patch.object(app, "_PRIVATE_LABELS", {app.label_fingerprint(label) for label in old_labels}):
            app.record_send("whatsapp", WA_GROUP, old_text, "21h30", "sent")
            connection = self.start_api()
            history = self.request_api(connection, "GET", "/api/history")["history"]
            self.assertIn("https://chat.whatsapp.com/example", history[0]["text"])
            records = [{"name": "旧称示例", "participant_name": "Anciennom", "attendance": "45 min"}]
            report = app.session_report(records, "21h30", date.today())
            for label in old_labels:
                self.assertNotIn(label, history[0]["text"])
                self.assertNotIn(label, report)
            self.assertEqual(app.load_send_history()[0]["text"], old_text)
            self.request_api(connection, "POST", "/api/terminology", {"presentation": {"show_original_text": True}})
            self.assertEqual(self.request_api(connection, "GET", "/api/history")["history"][0]["text"], old_text)

    def test_already_backfilled_record_cannot_silently_change_slot(self):
        with patch.object(app, "load_submissions", return_value=[{"id": "one", "slot": "13h", "backfilled": True}]), \
                patch.object(app, "update_submission") as update:
            with self.assertRaises(ValueError):
                app.change_submission_slot("one", "18h")
            update.assert_not_called()


    def test_whatsapp_quote_can_only_finish_the_active_team_form(self):
        config = app.save_config({"slots": {"21h30": {"send_time": "21:30",
            "equipes": {"1": {"whatsapp_group_jid": WA_GROUP}, "2": {"whatsapp_group_jid": WA_GROUP}},
            "team_sheets": {"1": SHEET_A, "2": SHEET_B}}}})
        voter = {"chat_id": WA_GROUP, "sender_jid": "123456789@s.whatsapp.net", "sender_name": "Test"}
        key = (WA_GROUP, "123456789")
        for team in ("1", "2"):
            app._send_whatsapp_followup_prompt(config, WA_GROUP, "21h30", f"poll-{team}", equipe=team)

        def vote(team):
            app.handle_whatsapp_event({**voter, "poll_id": f"poll-{team}", "poll_choice": "yes"})

        def reply(text, quote=""):
            app.handle_whatsapp_event({**voter, "text": text, "reply_to_message_id": quote})

        with (
            patch.object(app, "telegram_api", REAL_TELEGRAM_API),
            patch.object(app, "finish_submission", return_value=(True, None)),
        ):
            vote("1")
            reply("1", app.FORM_STATES[key]["_wa_message_id"])
            reply(date.today().strftime("%d/%m/%Y"))
            prompt_a = app.FORM_STATES[key]["_wa_message_id"]
            vote("2")
            self.assertEqual(app.FORM_STATES[key]["source_workbook_id"], SHEET_A)
            self.assertIn("/annuler", self.sent[-1][2])
            reply("/annuler")
            vote("2")
            reply("1")
            reply(date.today().strftime("%d/%m/%Y"))
            prompt_b = app.FORM_STATES[key]["_wa_message_id"]
            app.FORM_STATES.clear()
            app.WHATSAPP_BUTTONS.clear()
            app.restore_form_progress()
            reply("Anne\n0600000000", prompt_a)
            self.assertEqual(app.load_submissions(), [])
            self.assertIn("/start", self.sent[-1][2])
            reply("Bruno\n0600000001", prompt_b)
        record, = app.load_submissions()
        self.assertEqual((record["equipe"], record["source_workbook_id"], record["participant_name"]),
                         ("2", SHEET_B, "Bruno"))

    def test_whatsapp_reconnect_restarts_a_dead_bridge_then_waits_until_ready(self):
        connection = self.start_api()
        old_process = Mock()
        old_process.poll.return_value = 1
        new_process = Mock(pid=789)
        new_process.poll.return_value = None
        runtime = app.CONFIG_PATH.parent
        with (
            patch.object(app, "RUNTIME_DIR", runtime),
            patch.object(app, "WHATSAPP_BRIDGE_STOP", threading.Event()),
            patch.object(app, "WHATSAPP_BRIDGE_PROCESS", old_process),
            patch.object(app, "WHATSAPP_BRIDGE_PORT", 3900),
            patch.object(app, "WHATSAPP_BRIDGE_URL", "http://127.0.0.1:3900"),
            patch.object(app, "_find_free_local_port", return_value=3902),
            patch.object(app.shutil, "which", return_value="test-node"),
            patch.object(app.subprocess, "Popen", return_value=new_process) as launch,
            patch.object(app, "_stop_stale_whatsapp_bridge") as kill_stale,
            patch.object(app, "_whatsapp_bridge_request", side_effect=[
                ConnectionRefusedError(), {"connected": True}, {"ok": True, "connected": True},
            ]) as bridge,
        ):
            result = self.request_api(connection, "POST", "/api/whatsapp/reconnect", {})
            self.assertTrue(result["connected"])
            launch.assert_called_once()
            kill_stale.assert_not_called()
            self.assertEqual([call.args[:2] for call in bridge.call_args_list],
                             [("GET", "/status"), ("GET", "/status"), ("POST", "/reconnect")])
            self.assertEqual(app.WHATSAPP_BRIDGE_PROCESS, new_process)

    def test_manual_report_supplements_all_new_rows_in_the_same_period(self):
        config = self.configure("whatsapp")
        day = "2026-12-06"
        row = {"chat_id": WA_GROUP, "slot": "13h", "equipe": "1", "submitted_at": day + " 13:15:00",
               "id": "early", "participant_name": "First"}
        new_row = {**row, "id": "latest", "participant_name": "Latest"}
        with patch.object(app, "refresh_report_attendance"):
            app.write_submissions([row])
            first = app.send_manual_report("session", "13h", day, config, datetime(2026, 12, 6, 14))
            self.assertEqual(first["record_count"], 1)
            app.write_submissions([row, new_row])
            app.send_due_reports(config, datetime(2026, 12, 6, 16, 5))
            app.send_due_reports(config, datetime(2026, 12, 6, 16, 6))
            self.assertEqual(len(self.sent), 2)
            self.assertIn("Latest", self.sent[-1][2])
            self.assertNotIn("First", self.sent[-1][2])

    def test_telegram_long_report_resumes_after_confirmed_part_rejection(self):
        config = self.configure("telegram")
        day = "2026-12-06"
        row = {"chat_id": TG_GROUP, "slot": "13h", "equipe": "1", "submitted_at": day + " 13:15:00"}
        app.write_submissions([{**row, "id": str(index), "participant_name": f"Person {index:03d} " + "😀" * 25}
                               for index in range(120)])
        attempts = 0

        def inject_rejection(config, method, payload):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                raise app.TelegramRejected("Please retry")
            return self.telegram(config, method, payload)

        with patch.object(app, "refresh_report_attendance"), patch.object(app, "telegram_api", side_effect=inject_rejection):
            now = datetime(2026, 12, 6, 16, 5)
            app.send_due_reports(config, now)
            self.assertEqual(len(self.sent), 1)
            self.assertTrue(self.sent[0][2].startswith("[1/"))
            app.send_manual_report("session", "13h", day, config, now)
            self.assertGreater(len(self.sent), 2)
            self.assertTrue(self.sent[1][2].startswith("[2/"))
            self.assertTrue(all(len(text.encode("utf-16-le")) // 2 <= 4096 for _, _, text in self.sent))
            all_sent = "\n".join(text for _, _, text in self.sent)
            self.assertTrue(all(all_sent.count(f"Person {index:03d}") == 1 for index in range(120)))

    def test_telegram_checkpoint_failure_waits_for_confirmed_receipt(self):
        config = self.configure("telegram")
        connection = self.start_api()
        day = "2026-12-06"
        now = datetime(2026, 12, 6, 16, 5)
        app.write_submissions([{"id": "row", "chat_id": TG_GROUP, "slot": "13h", "equipe": "1",
                                "submitted_at": day + " 13:15:00", "participant_name": "Example"}])
        save = app.save_task_runs

        def fail_final_checkpoint(updates):
            if any(key.startswith("report:sent:") and value.get("sent_ids") for key, value in updates.items()):
                raise OSError("test interrupted checkpoint")
            return save(updates)

        with patch.object(app, "refresh_report_attendance"):
            with patch.object(app, "save_task_runs", side_effect=fail_final_checkpoint):
                result = app.send_manual_report("session", "13h", day, config, now)
            self.assertEqual((result["group_count"], result["uncertain_count"], len(self.sent)), (0, 1, 1))
            app.send_due_reports(config, now)
            self.assertEqual(app.send_manual_report("session", "13h", day, config)["uncertain_count"], 1)
            self.assertEqual(len(self.sent), 1)
            pending, = app.send_manual_report("session", "13h", day, config, preview=True)["uncertain"]
            self.request_api(connection, "POST", "/api/report/resolve-delivery", {"id": pending["id"], "received": True})
            self.assertEqual(app.send_manual_report("session", "13h", day, config)["already_sent_count"], 1)
            self.assertEqual(len(self.sent), 1)

    def test_telegram_timeout_needs_explicit_missing_confirmation_before_resend(self):
        config = self.configure("telegram")
        day = "2026-12-06"
        app.write_submissions([{"id": "row", "chat_id": TG_GROUP, "slot": "13h",
                                "submitted_at": day + " 13:15:00", "participant_name": "Example"}])
        with patch.object(app, "refresh_report_attendance"):
            with patch.object(app, "telegram_api", side_effect=TimeoutError()):
                self.assertEqual(app.send_manual_report("session", "13h", day, config)["uncertain_count"], 1)
            pending, = app.send_manual_report("session", "13h", day, config, preview=True)["uncertain"]
            self.assertEqual(app.send_manual_report("session", "13h", day, config)["uncertain_count"], 1)
            self.assertEqual(self.sent, [])
            app.resolve_telegram_report(pending["id"], False)
            self.assertEqual(app.send_manual_report("session", "13h", day, config)["group_count"], 1)
            self.assertEqual(len(self.sent), 1)

    def test_imported_attendance_rules_drive_participation_and_offline_checks(self):
        connection = self.start_api()
        self.assertTrue(app.attendance_is_participation("45mins"))
        self.assertFalse(app.attendance_is_participation("35mins"))
        self.assertFalse(app.attendance_is_participation("ONLINE_OK"))
        self.assertFalse(app.attendance_is_participation("没有参加"))
        self.assertIsNone(app._offline_minutes("01/10 18mins DROP_OFF"))

        custom_rules = {
            "attendance_rules": {
                "pass_minutes": 30,
                "offline_keywords": ["DROP_OFF"],
                "online_keywords": ["ONLINE_OK"],
                "pass_prefixes": ["PASS_"],
                "absent_keywords": ["NO_SHOW", "没有参加"],
            }
        }
        self.request_api(connection, "POST", "/api/terminology", custom_rules)

        self.assertTrue(app.attendance_is_participation("ONLINE_OK"))
        self.assertTrue(app.attendance_is_participation("PASS_TAG"))
        self.assertTrue(app.attendance_is_participation("35mins"))
        self.assertFalse(app.attendance_is_participation("DROP_OFF"))
        self.assertFalse(app.attendance_is_participation("ONLINE_OK 50mins DROP_OFF"))
        self.assertFalse(app.attendance_is_participation("NO_SHOW"))
        self.assertFalse(app.attendance_is_participation("25mins"))

        self.assertEqual(app._offline_minutes("01/10 18mins DROP_OFF"), 18)
        self.assertEqual(app.attendance_minutes("NO_SHOW"), 0)
        sample_record = {
            "backfilled": True,
            "attendance_checked_at": "2026-12-09 08:00:00",
            "attendance_status": "done",
            "attendance_error": "",
        }
        self.assertEqual(app._missing_reason(sample_record, "NO_SHOW"), "absent")

        self.request_api(connection, "POST", "/api/terminology", {"attendance_rules": {"pass_minutes": 0}}, status=400)
        self.request_api(connection, "POST", "/api/terminology", {"attendance_rules": {"pass_minutes": True}}, status=400)
        self.request_api(connection, "POST", "/api/terminology", {"attendance_rules": {"offline_keywords": [""]}}, status=400)

        self.request_api(connection, "POST", "/api/terminology", {})
        self.assertEqual(app.attendance_rules()["pass_minutes"], 40)
        self.assertFalse(app.attendance_is_participation("35mins"))
        self.assertFalse(app.attendance_is_participation("ONLINE_OK"))




class SecurityHardeningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        runtime = root / "runtime"
        runtime.mkdir()
        self.patcher = patch.multiple(
            app,
            DATA_DIR=root,
            RUNTIME_DIR=runtime,
            CONFIG_PATH=root / "config.json",
            SUBMISSIONS_PATH=runtime / "submissions.json",
            TASK_RUNS_PATH=runtime / "task_runs.json",
            SEND_HISTORY_PATH=runtime / "send_history.json",
            CREDENTIALS_PATH=root / "credentials.json",
            TOKEN_PATH=root / "token.json",
            LOG_PATH=runtime / "app.log",
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.addCleanup(self.temp.cleanup)

    def _start_api(self):
        server = app._SingleInstanceHTTPServer(("127.0.0.1", 0), app.Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        connection = http.client.HTTPConnection(*server.server_address, timeout=5)
        self.addCleanup(connection.close)
        return connection

    def test_host_forced_to_loopback_and_cannot_be_overwritten_via_api(self):
        app.CONFIG_PATH.write_text(json.dumps({"host": "0.0.0.0", "port": 80}), encoding="utf-8")
        loaded = app.load_config()
        self.assertEqual(loaded["host"], "127.0.0.1")
        self.assertEqual(loaded["port"], 3898)

        connection = self._start_api()
        connection.request("POST", "/api/config", json.dumps({"host": "0.0.0.0"}), {"Content-Type": "application/json"})
        response = connection.getresponse()
        body = json.loads(response.read())
        self.assertEqual(response.status, 200)
        self.assertEqual(body["config"]["host"], "127.0.0.1")

    def test_cross_site_simple_form_post_and_oversized_body_are_rejected(self):
        connection = self._start_api()
        connection.request("POST", "/api/config", "{}", {"Content-Type": "text/plain"})
        csrf_resp = connection.getresponse()
        csrf_resp.read()
        self.assertEqual(csrf_resp.status, 403)

        # Verify oversized Content-Length and chunked body are rejected before buffering into memory.
        size_conn = self._start_api()
        size_conn.putrequest("POST", "/api/config")
        size_conn.putheader("Content-Type", "application/json")
        size_conn.putheader("Content-Length", str(app.MAX_REQUEST_BODY_BYTES + 128))
        size_conn.putheader("Connection", "close")
        size_conn.endheaders()
        size_resp = size_conn.getresponse()
        size_body = json.loads(size_resp.read())
        self.assertEqual(size_resp.status, 400)
        self.assertFalse(size_body["ok"])

        chunk_conn = self._start_api()
        chunk_conn.putrequest("POST", "/api/config")
        chunk_conn.putheader("Content-Type", "application/json")
        chunk_conn.putheader("Transfer-Encoding", "chunked")
        chunk_conn.putheader("Connection", "close")
        chunk_conn.endheaders()
        chunk_conn.send(f"{app.MAX_REQUEST_BODY_BYTES + 1:x}\r\n".encode("ascii"))
        chunk_resp = chunk_conn.getresponse()
        chunk_body = json.loads(chunk_resp.read())
        self.assertEqual(chunk_resp.status, 400)
        self.assertFalse(chunk_body["ok"])

    def test_oauth_uri_validation_and_gemini_header_auth(self):
        with self.assertRaises(RuntimeError):
            app._validated_google_oauth_uri("https://evil.example/oauth", "https://accounts.google.com/o/oauth2/auth", app._GOOGLE_AUTH_HOSTS)
        with self.assertRaises(RuntimeError):
            app._validated_google_oauth_uri("http://accounts.google.com/o/oauth2/auth", "https://accounts.google.com/o/oauth2/auth", app._GOOGLE_AUTH_HOSTS)

        with self.assertRaises(ValueError):
            app._gemini_chat("secret-key", "../other-endpoint", [{"role": "user", "parts": [{"text": "hi"}]}])

        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps({"candidates": [{"content": {"parts": [{"text": "Bonjour"}]}}]}).encode("utf-8")

        def fake_urlopen(request, timeout=30):
            captured["url"] = request.full_url
            captured["headers"] = {k.lower(): v for k, v in request.header_items()}
            return FakeResponse()

        with patch.object(app.urllib.request, "urlopen", side_effect=fake_urlopen):
            reply = app._gemini_chat("AIzaFakeTestKey123456", "gemini-2.5-flash", [{"role": "user", "parts": [{"text": "hi"}]}], language="fr")
        self.assertEqual(reply, "Bonjour")
        self.assertNotIn("AIzaFakeTestKey123456", captured["url"])
        self.assertEqual(captured["headers"].get("x-goog-api-key"), "AIzaFakeTestKey123456")

    def test_secret_redaction_scrubs_tokens_and_keys(self):
        raw = "GET https://api.telegram.org/bot123456789:AAFakeSecretToken_abc/sendMessage?key=AIzaTest123 Bearer my-secret-token"
        cleaned = app._redact_secrets(raw)
        self.assertNotIn("AAFakeSecretToken_abc", cleaned)
        self.assertNotIn("AIzaTest123", cleaned)
        self.assertNotIn("my-secret-token", cleaned)
        self.assertIn("bot<redacted>", cleaned)

    def test_dpapi_encrypts_config_and_token_on_disk_and_strips_backups(self):
        bot_token = "987654321:AAFakeTelegramBotToken_XYZ"
        gemini_key = "AIzaFakeGeminiApiKeyForTesting123"
        app.save_config({
            "telegram_bot_token": bot_token,
            "gemini": {"api_key": gemini_key, "model": "gemini-2.5-flash"},
        })

        raw_cfg_text = app.CONFIG_PATH.read_text(encoding="utf-8")
        raw_cfg = json.loads(raw_cfg_text)
        if app.os.name == "nt":
            self.assertNotIn(bot_token, raw_cfg_text)
            self.assertNotIn(gemini_key, raw_cfg_text)
            self.assertTrue(raw_cfg["telegram_bot_token"].startswith("dpapi:v1:"))
            self.assertTrue(raw_cfg["gemini"]["api_key"].startswith("dpapi:v1:"))

        loaded_cfg = app.load_config()
        self.assertEqual(loaded_cfg["telegram_bot_token"], bot_token)
        self.assertEqual(loaded_cfg["gemini"]["api_key"], gemini_key)

        app._save_google_token({
            "access_token": "ya29.fake-access-token",
            "refresh_token": "1//fake-refresh-token",
            "expires_at": app.time.time() + 3600,
        })
        raw_token_text = app.TOKEN_PATH.read_text(encoding="utf-8")
        raw_token = json.loads(raw_token_text)
        if app.os.name == "nt":
            self.assertNotIn("ya29.fake-access-token", raw_token_text)
            self.assertNotIn("1//fake-refresh-token", raw_token_text)
            self.assertTrue(raw_token["access_token"].startswith("dpapi:v1:"))
            self.assertTrue(raw_token["refresh_token"].startswith("dpapi:v1:"))
        loaded_token = app._load_google_token()
        self.assertEqual(loaded_token["access_token"], "ya29.fake-access-token")
        self.assertEqual(loaded_token["refresh_token"], "1//fake-refresh-token")

        manifest = app.run_data_backup("manual")
        backup_cfg = json.loads((app._backup_dir() / manifest["id"] / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(backup_cfg["telegram_bot_token"], "")
        self.assertEqual(backup_cfg["gemini"]["api_key"], "")

        # Legacy plaintext config remains readable without manual intervention.
        app.atomic_write_json(app.CONFIG_PATH, {
            "telegram_bot_token": bot_token,
            "gemini": {"api_key": gemini_key, "model": "gemini-2.5-flash"},
        })
        compat_cfg = app.load_config()
        self.assertEqual(compat_cfg["telegram_bot_token"], bot_token)
        self.assertEqual(compat_cfg["gemini"]["api_key"], gemini_key)

    def test_oauth_state_expires_after_ttl(self):
        connection = self._start_api()
        with app.OAUTH_LOCK:
            app.OAUTH_STATE = "valid-state"
            app.OAUTH_CODE_VERIFIER = "valid-verifier"
            app.OAUTH_STATE_EXPIRES_AT = app.time.monotonic() - 1.0
        connection.request("GET", "/oauth/callback?state=valid-state&code=abc")
        response = connection.getresponse()
        body = json.loads(response.read())
        self.assertEqual(response.status, 400)
        self.assertIn("过期", body.get("error", ""))
        self.assertEqual(app.OAUTH_STATE, "")
        self.assertEqual(app.OAUTH_CODE_VERIFIER, "")

    def test_google_sheets_helpers_reject_non_google_host(self):
        for bad_url in (
            "http://sheets.googleapis.com/v4/spreadsheets/abc",
            "https://evil.example/v4/spreadsheets/abc",
            "https://user:pass@sheets.googleapis.com/v4/spreadsheets/abc",
        ):
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    app.google_get(bad_url)
                with self.assertRaises(ValueError):
                    app.google_write(bad_url, {"values": []})

    def test_host_header_and_cross_port_browser_requests_are_rejected(self):
        connection = self._start_api()
        for bad_host in ("", "evil.example:3898", "127.0.0.1:9999", "127.0.0.1:abc"):
            with self.subTest(host=bad_host):
                connection.request("GET", "/api/health", headers={"Host": bad_host})
                response = connection.getresponse()
                response.read()
                self.assertEqual(response.status, 403)

        for browser_headers in (
            {"Origin": "http://127.0.0.1:8080"},
            {"Referer": "http://localhost:8080/evil"},
            {"Sec-Fetch-Site": "same-site"},
        ):
            with self.subTest(headers=browser_headers):
                connection.request("POST", "/api/config", "{}", browser_headers)
                response = connection.getresponse()
                response.read()
                self.assertEqual(response.status, 403)

    def test_oauth_callback_allows_top_level_navigation_and_enforces_state(self):
        connection = self._start_api()
        with app.OAUTH_LOCK:
            app.OAUTH_STATE = "expected-state"
            app.OAUTH_CODE_VERIFIER = "expected-verifier"
            app.OAUTH_STATE_EXPIRES_AT = app.time.monotonic() + 60.0
        connection.request(
            "GET",
            "/oauth/callback?state=wrong-state&code=abc",
            headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"},
        )
        response = connection.getresponse()
        body = json.loads(response.read())
        self.assertEqual(response.status, 400)
        self.assertIn("校验失败", body.get("error", ""))

    def test_api_auth_secret_enforced_when_configured(self):
        connection = self._start_api()
        with patch.object(app, "API_AUTH_SECRET", "session-secret-123"):
            connection.request("GET", "/api/health")
            health_resp = connection.getresponse()
            health_body = json.loads(health_resp.read())
            self.assertEqual(health_resp.status, 200)
            self.assertEqual(health_body.get("app_version"), app.APP_VERSION)
            self.assertTrue(health_body.get("auth_required"))

            for method, endpoint in (("GET", "/api/status"), ("POST", "/api/config")):
                connection.request(method, endpoint, "{}" if method == "POST" else None)
                unauth_resp = connection.getresponse()
                unauth_resp.read()
                self.assertEqual(unauth_resp.status, 401)

            connection.request("GET", "/api/status", headers={"X-ScheduleDesk-Token": "session-secret-123"})
            auth_resp = connection.getresponse()
            auth_body = json.loads(auth_resp.read())
            self.assertEqual(auth_resp.status, 200)
            self.assertTrue(auth_body.get("ok"))

    def test_telegram_api_rejects_malformed_token_and_method(self):
        with self.assertRaises(app.TelegramRejected):
            app.telegram_api({"telegram_bot_token": "123:bad/../path"}, "sendMessage", {})
        with self.assertRaises(ValueError):
            app.telegram_api({"telegram_bot_token": "123:valid_token"}, "sendMessage?evil=1", {})

    def test_redact_secrets_scrubs_standalone_google_tokens(self):
        raw = "key=AIzaSyDummyKeyValue1234567890 access=ya29.a0AfH6SMDummyToken refresh=1//0gDummyRefreshToken123"
        cleaned = app._redact_secrets(raw)
        self.assertNotIn("AIzaSyDummyKeyValue1234567890", cleaned)
        self.assertNotIn("ya29.a0AfH6SMDummyToken", cleaned)
        self.assertNotIn("1//0gDummyRefreshToken123", cleaned)

    def test_get_whatsapp_groups_returns_redacted_json_error_on_failure(self):
        connection = self._start_api()
        with patch.object(app, "_whatsapp_bridge_request", side_effect=RuntimeError("Bearer secret-xyz failed")):
            connection.request("GET", "/api/whatsapp/groups")
            response = connection.getresponse()
            body = json.loads(response.read())
            self.assertEqual(response.status, 400)
            self.assertFalse(body["ok"])
            self.assertNotIn("secret-xyz", body["error"])

    def test_api_status_and_config_never_expose_plaintext_secrets(self):
        connection = self._start_api()
        bot_token = "123456:AAFakeBotTokenForWriteOnlyTest"
        gemini_key = "AIzaFakeGeminiKeyForWriteOnlyTest"

        connection.request("POST", "/api/config", json.dumps({
            "telegram_bot_token": bot_token,
            "gemini": {"api_key": gemini_key, "model": "gemini-2.5-flash"},
        }), {"Content-Type": "application/json"})
        post_body = json.loads(connection.getresponse().read())
        self.assertEqual(post_body["config"]["telegram_bot_token"], "")
        self.assertEqual(post_body["config"]["gemini"]["api_key"], "")
        self.assertTrue(post_body["config"]["has_telegram_bot_token"])
        self.assertTrue(post_body["config"]["has_gemini_api_key"])

        connection.request("GET", "/api/status")
        status_body = json.loads(connection.getresponse().read())
        self.assertEqual(status_body["config"]["telegram_bot_token"], "")
        self.assertEqual(status_body["config"]["gemini"]["api_key"], "")
        self.assertTrue(status_body["config"]["has_telegram_bot_token"])
        self.assertTrue(status_body["config"]["has_gemini_api_key"])

        # Saving unrelated settings with empty secret fields preserves stored secrets.
        connection.request("POST", "/api/config", json.dumps({
            "marker": "WSP2",
            "telegram_bot_token": "",
            "gemini": {"api_key": "", "model": "gemini-2.5-pro"},
        }), {"Content-Type": "application/json"})
        preserve_body = json.loads(connection.getresponse().read())
        self.assertTrue(preserve_body["config"]["has_telegram_bot_token"])
        self.assertTrue(preserve_body["config"]["has_gemini_api_key"])
        loaded = app.load_config()
        self.assertEqual(loaded["telegram_bot_token"], bot_token)
        self.assertEqual(loaded["gemini"]["api_key"], gemini_key)

        # Explicit clear flags remove the saved secrets.
        connection.request("POST", "/api/config", json.dumps({
            "clear_telegram_bot_token": True,
            "gemini": {"clear_api_key": True, "model": "gemini-2.5-pro"},
        }), {"Content-Type": "application/json"})
        cleared_body = json.loads(connection.getresponse().read())
        self.assertFalse(cleared_body["config"]["has_telegram_bot_token"])
        self.assertFalse(cleared_body["config"]["has_gemini_api_key"])
        loaded_after_clear = app.load_config()
        self.assertEqual(loaded_after_clear["telegram_bot_token"], "")
        self.assertEqual(loaded_after_clear["gemini"]["api_key"], "")

    def test_unconfigured_group_blocks_ai_and_configured_group_is_rate_limited(self):
        config = {
            **app.load_config(),
            "telegram_bot_token": "42:test",
            "gemini": {"api_key": "AIzaFakeKeyForRateLimitTest123", "model": "gemini-2.5-flash"},
            "slots": {
                **app.load_config()["slots"],
                "13h": {
                    **app.load_config()["slots"]["13h"],
                    "send_channel": "telegram",
                    "telegram_recipients": ["-100999"],
                },
            },
        }
        with patch.object(app, "send_ai_chat_reply") as ai_mock:
            app._handle_telegram_update(config, {
                "message": {
                    "chat": {"id": -100777, "type": "supergroup"},
                    "from": {"id": 555, "first_name": "Guest"},
                    "text": "@bot bonjour",
                },
            })
            ai_mock.assert_not_called()

        with patch.object(app, "AI_CHAT_RATE_HISTORY", {}), \
                patch.object(app, "_gemini_chat", return_value="Bonjour!") as gemini_mock, \
                patch.object(app, "send_telegram") as tg_mock:
            for idx in range(7):
                app.send_ai_chat_reply(config, "-100999", {"id": 555, "first_name": "Member"}, f"hi {idx}")
            self.assertEqual(gemini_mock.call_count, app.AI_CHAT_MAX_PER_MINUTE)
            self.assertEqual(tg_mock.call_count, app.AI_CHAT_MAX_PER_MINUTE)

    def test_google_credentials_priority_and_import_api(self):
        bundled_payload = {
            "installed": {
                "client_id": "bundled-client-id.apps.googleusercontent.com",
                "client_secret": "bundled-secret",
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        }
        user_payload = {
            "installed": {
                "client_id": "user-client-id.apps.googleusercontent.com",
                "client_secret": "user-secret",
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        }

        with tempfile.TemporaryDirectory() as sandbox_dir:
            sandbox_path = Path(sandbox_dir)
            user_creds_file = sandbox_path / "credentials.json"
            bundled_creds_file = sandbox_path / "bundled_google_oauth.json"
            with patch.object(app, "CREDENTIALS_PATH", user_creds_file), \
                    patch.object(app, "BUNDLED_CREDENTIALS_PATH", bundled_creds_file):
                with self.assertRaises(RuntimeError):
                    app._credentials()
                self.assertEqual(app._google_credentials_source(), "none")

                bundled_creds_file.write_text(json.dumps(bundled_payload), encoding="utf-8")
                self.assertEqual(app._google_credentials_source(), "bundled")
                self.assertEqual(app._credentials()["client_id"], "bundled-client-id.apps.googleusercontent.com")

                connection = self._start_api()
                connection.request("GET", "/api/google/status")
                status_before = json.loads(connection.getresponse().read())
                self.assertTrue(status_before["has_credentials"])
                self.assertEqual(status_before["credentials_source"], "bundled")

                bad_payload = {"installed": {"client_id": "x", "client_secret": "y", "token_uri": "https://evil.example/token"}}
                connection.request("POST", "/api/google/credentials", json.dumps(bad_payload), {"Content-Type": "application/json"})
                bad_resp = connection.getresponse()
                bad_resp.read()
                self.assertEqual(bad_resp.status, 400)

                connection.request("POST", "/api/google/credentials", json.dumps(user_payload), {"Content-Type": "application/json"})
                ok_resp = connection.getresponse()
                ok_body = json.loads(ok_resp.read())
                self.assertEqual(ok_resp.status, 200)
                self.assertEqual(ok_body.get("credentials_source"), "user")

                self.assertEqual(app._google_credentials_source(), "user")
                self.assertEqual(app._credentials()["client_id"], "user-client-id.apps.googleusercontent.com")


if __name__ == "__main__":
    unittest.main()

