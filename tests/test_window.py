from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QComboBox, QLineEdit, QPushButton

from voice_harness.application import Application
from voice_harness.contracts import Message, VoiceError
from voice_harness.decisions import CAPABILITY, read_settings
from voice_harness.harness import Harness, Outcome
from voice_harness.node_protocol import ModelChoice, ModelDefaults, NodeStatus, Offer, TtsChoice, TtsDefaults, TtsVoice
from voice_harness.nodes import NodesPanel
from voice_harness.phone_audio import PhoneAudio
from voice_harness.phone_pairing import PhonePairing
from voice_harness.placement import Candidate, Peer
from voice_harness.presets import Recipe
from voice_harness.receiver import PlaybackReceiver
from voice_harness.settings import Settings, WORKER_DEFAULT
from voice_harness.state import State
from voice_harness.window import Window


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.settings = Settings(root, root / "bundle")
        self.state = State(self.settings.local)
        self.open_window()
        self.addCleanup(self.close_window)

    def open_window(self):
        self.window = Window(Application(self.settings, Harness(self.state)))
        self.window.show()

    def close_window(self):
        self.window.close()
        self.wait_for(lambda: self.window.operation is None)
        self.app.processEvents()

    def wait_for(self, condition):
        deadline = time.monotonic() + 3
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            QTest.qWait(10)

    def test_small_display_caps_window_and_scrolls_the_whole_view(self):
        window = self.window
        scroll = window.content_scroll
        self.assertTrue(window.screen().availableGeometry().contains(window.frameGeometry()))
        work_area = QRect(40, 30, 460, 320)
        window.resize(2000, 1500)
        window.fit_work_area(work_area)
        self.assertTrue(work_area.contains(window.frameGeometry()))
        self.assertFalse(window.isMaximized())

        window.navigation.show_page(window.completion)
        window.completion.setMinimumWidth(work_area.width() + 80)
        self.app.processEvents()
        vertical = scroll.verticalScrollBar()
        self.assertGreater(vertical.maximum(), 0)
        self.assertGreater(scroll.horizontalScrollBar().maximum(), 0)
        before = vertical.maximum()
        window.status.setText("\n".join(["Synthetic operation status"] * 24))
        self.wait_for(lambda: vertical.maximum() > before)
        self.assertTrue(work_area.contains(window.frameGeometry()))

        navigation_y = window.navigation.y()
        scroll.ensureWidgetVisible(window.start)
        self.assertGreater(vertical.value(), 0)
        self.assertTrue(scroll.viewport().rect().contains(window.start.mapTo(scroll.viewport(), QPoint())))
        self.assertEqual(window.navigation.y(), navigation_y)
        self.assertTrue(window.navigation.groups.isVisible())
        self.assertTrue(window.navigation.subtabs.currentWidget().isVisible())
        window.navigation.show_page(window.sst_page)
        self.assertEqual(vertical.value(), 0)

    def test_tab_groups_and_phone_link(self):
        window = self.window
        nav = window.navigation
        phone = window.enable_phone("http://127.0.0.1:8768", PhonePairing())
        gateway = SimpleNamespace(active=None, origin="http://127.0.0.1:8768", receivers=lambda: ())
        presence = SimpleNamespace(refresh=lambda: None, snapshot=lambda: (True, ()))
        nodes = NodesPanel(gateway, lambda: "Local processing", lambda: nav.show_page(phone), presence=presence)
        self.addCleanup(nodes.close_polling)
        nav.add_page("Network", "Nodes", nodes, first=True)

        self.assertEqual([nav.groups.tabText(i) for i in range(nav.groups.count())],
                         ["Chat", "Voice", "Decision", "Network"])
        for index, names, page in (
            (0, ["Sessions", "Local Model", "Cloud Model"], window.chat_page),
            (1, ["SST", "TTS", "Voice cloning"], window.sst_page),
            (2, ["JevOS"], window.decision_controls),
            (3, ["Nodes", "Routing", "Phone"], nodes),
        ):
            QTest.mouseClick(nav.groups, Qt.MouseButton.LeftButton, pos=nav.groups.tabRect(index).center())
            bar = nav.subtabs.currentWidget()
            self.assertEqual([bar.tabText(i) for i in range(bar.count())], names)
            self.assertIs(nav.current_page, page)
            self.assertTrue(page.isVisible())

        link = next(button for button in nodes.findChildren(QPushButton)
                    if button.text() == "Open phone routing")
        link.click()
        self.assertIs(nav.current_page, phone)
        nav.show_page(window.completion)
        self.assertFalse(phone.isVisible())
        self.assertIs(nav.current_page, window.completion)
        nav.groups.setCurrentIndex(3)
        self.assertIs(nav.current_page, phone)

    def test_compact_chat_fits_with_playback_open(self):
        window = self.window
        window.resize(940, 630)
        window.playback.toggle.setChecked(True)
        for number in range(30):
            window.chat_view.put(str(number), "Marc", "API", "Synthetic conversation text.")
        self.wait_for(lambda: window.chat_view.verticalScrollBar().maximum() > 0)
        scroll = window.content_scroll
        self.assertEqual(scroll.verticalScrollBar().maximum(), 0)
        self.assertLessEqual(window.chat_view.height(), 232)
        for widget in (window.microphone, window.speaker, window.playback.save, window.start, window.status):
            position = widget.mapTo(scroll.viewport(), QPoint())
            self.assertTrue(scroll.viewport().rect().contains(QRect(position, widget.size())))

    def test_chat_playback_collapses_with_keyboard_and_preserves_values(self):
        controls = self.window.playback
        self.assertFalse(controls.details.isVisible())
        QTest.keyClick(controls.toggle, Qt.Key.Key_Space)
        self.assertTrue(controls.details.isVisible())
        controls.speed.setValue(110)
        controls.bands[0].setValue(3)
        controls.mute.setChecked(True)
        QTest.keyClick(controls.toggle, Qt.Key.Key_Space)
        self.assertFalse(controls.details.isVisible())
        self.assertEqual(controls.toggle.accessibleDescription(), "Collapsed")
        settings = controls.apply_to(self.window.application.voice)
        self.assertEqual((settings.speed, settings.bass), (0, 3))
        QTest.keyClick(controls.toggle, Qt.Key.Key_Space)
        self.assertEqual(controls.speed.value(), 110)
        self.assertTrue(controls.mute.isChecked())

    def test_immediate_progress_navigation_stop_and_terminal_state(self):
        working = Event()

        def operation(worker, stop):
            worker.report("stage", "Listening")
            worker.report("message", Message("turn", "Marc", "<b>plain</b>", "Dictating"))
            working.set()
            stop.wait(2)
            return "Done"

        self.window.playback.mute.setChecked(True)
        with patch("voice_harness.application.CallOperation", return_value=operation) as factory:
            self.window.start.click()
            self.assertEqual(factory.call_args.args[2].speed, 0)
            self.assertTrue(self.window.progress.isVisible())
            self.assertFalse(self.window.start.isEnabled())
            self.wait_for(lambda: self.window.status.text() == "Listening")
            self.assertTrue(working.is_set())
            self.assertEqual(self.window.progress.accessibleName(), "Listening")
            self.assertEqual(self.window.chat_view.entries["turn"][2].text(), "<b>plain</b>")
            self.window.navigation.show_page(self.window.sst_page)
            self.assertTrue(self.window.progress.isVisible())
            self.window.stop.click()
            self.assertIn("Stopping", self.window.status.text())
            self.wait_for(lambda: self.window.operation is None)
        self.assertEqual(self.window.status.text(), "Call stopped.")
        self.assertFalse(self.window.progress.isVisible())
        self.assertTrue(self.window.start.isEnabled())

    def test_memory_guard_setting_applies_to_the_next_job(self):
        self.assertFalse(self.window.strict_memory.isChecked())
        self.window.navigation.show_page(self.window.sst_page)
        self.assertTrue(self.window.strict_memory.isVisible())
        self.window.strict_memory.setChecked(True)
        self.window.save.click()
        self.assertTrue(self.settings.load_sst()[1])
        with patch("voice_harness.application.CallOperation", return_value=lambda *_: "Call ended."):
            self.window.start.click()
            self.assertIsNotNone(self.window.operation)
            self.assertTrue(self.window.operation.strict_memory)
            self.wait_for(lambda: self.window.operation is None)
        self.assertTrue(self.window.strict_memory.isEnabled())

    def test_tts_tab_edits_an_office_only_voice_and_retains_the_local_selection(self):
        app = self.window.application
        node = str(uuid4())
        installed = Offer("tts", "18m", "cuda", "original", "a" * 64)
        defaults = TtsDefaults(3, TtsChoice(installed, 0.32))
        status = NodeStatus(node, "Office PC", (installed,), (), (), None, None, None,
                            tts_voices=(TtsVoice(defaults.choice, "Office only"),),
                            tts_defaults=defaults, tts_editable=True)
        client = SimpleNamespace(url="http://127.0.0.1:18771", status=lambda: status)
        app.placement.peers[node] = Peer("Office PC", client, ("tts",))
        route = self.window.routing.choices["tts"]
        route.addItem("Office PC", node)
        route.setCurrentIndex(route.findData(node))
        with patch.object(app.placement, "snapshot", return_value={node: Candidate("Office PC", status)}):
            self.window.routing.save.click()
            self.window.navigation.show_page(self.window.tts_page)
            editor = self.window.routed_tts
            self.assertIs(self.window.tts_page.currentWidget(), editor)
            self.assertEqual(editor.form.voice.currentText(), "Office only")
            self.assertEqual(editor.form.device.currentData(), "cuda")
            editor.form.temperature.setValue(0.56)
            with patch.object(app, "start_preview") as preview:
                editor.preview.click()
                self.assertEqual(preview.call_args.args[0], TtsChoice(installed, 0.56))
            editor.save.click()
            self.assertEqual(self.settings.load_routed_tts(node), TtsChoice(installed, 0.56))
            with patch("voice_harness.application.CallOperation", return_value=lambda *_: "Done") as call:
                self.window.start.click()
                self.wait_for(lambda: self.window.operation is None)
                self.assertEqual(call.call_args.kwargs["tts_preference"], TtsChoice(installed, 0.56))
            editor.worker_settings.click()
            self.assertEqual(editor.worker_form.settings(), defaults.choice)
            with patch.object(app, "_write_worker_tts", return_value="Saved.") as write:
                editor.worker_form.temperature.setValue(0.45)
                editor.worker_save.click()
                self.wait_for(lambda: self.window.operation is None)
                self.assertEqual(write.call_args.args[1:3], (3, TtsChoice(installed, 0.45)))
            newer = TtsDefaults(4, TtsChoice(installed, 0.45))
            client.status = lambda: replace(status, tts_defaults=newer)
            editor.worker_reload.click()
            self.wait_for(lambda: self.window.operation is None)
            self.assertEqual(editor.worker_revision, 4)
            self.assertEqual(editor.worker_form.settings(), newer.choice)
            editor.follow.setChecked(True)
            editor.save.click()
            self.assertEqual(self.settings.load_routed_tts(node), WORKER_DEFAULT)
            route.setCurrentIndex(route.findData("local"))
            self.window.routing.save.click()
            self.assertIs(self.window.tts_page.currentWidget(), self.window.tts)
            self.assertEqual(self.window.tts.voice.currentData(), "alba")

    def test_routed_sst_and_jevos_preserve_local_settings_and_independent_enablement(self):
        app = self.window.application
        node = str(uuid4())
        recognition = ModelChoice(Offer("stt", "fluid-speech-pro", "vulkan"), 6)
        decision = ModelChoice(Offer("decision", "jevos-v5", "vulkan"))
        stt_defaults, jevos_defaults = ModelDefaults(2, recognition), ModelDefaults(1, decision)
        status = NodeStatus(node, "Office PC", (recognition.offer, decision.offer), (), (), None, None, None,
                            model_defaults={"stt": stt_defaults, "decision": jevos_defaults},
                            model_editable=("stt", "decision"))
        client = SimpleNamespace(url="http://127.0.0.1:18771", status=lambda: status)
        app.placement.peers[node] = Peer("Office PC", client, ("stt", "decision"))
        sst_route, jevos_route = (self.window.routing.choices[kind] for kind in ("stt", "decision"))
        for route in (sst_route, jevos_route):
            route.addItem("Office PC", node)
            route.setCurrentIndex(route.findData(node))
        with patch.object(app.placement, "snapshot", return_value={node: Candidate("Office PC", status, client)}):
            self.window.routing.save.click()
            self.window.navigation.show_page(self.window.sst_page)
            sst = self.window.routed_sst
            self.assertTrue(sst.isVisible())
            self.assertFalse(self.window.dictation.model.isVisible())
            self.assertEqual(sst.form.settings(), recognition)
            sst.form.threads.setValue(7)
            self.window.dictation.threshold.setValue(-44)
            self.window.save.click()
            manual = replace(recognition, threads=7)
            self.assertEqual(self.settings.load_routed_sst()[node], manual)
            preserved, _ = self.settings.load_sst()
            self.assertEqual((preserved.model, preserved.threads, preserved.threshold), ("multilingual", 4, -44))
            with patch("voice_harness.application.CallOperation", return_value=lambda *_: "Done") as factory:
                self.window.start.click()
                self.wait_for(lambda: self.window.operation is None)
                self.assertEqual(factory.call_args.kwargs["sst_preference"], manual)
                self.assertEqual(factory.call_args.args[1].stt_backend, "vulkan")
            sst.open_worker.click()
            sst.worker_form.threads.setValue(8)
            with patch.object(app, "_worker_model_settings", return_value="Saved.") as write:
                sst.save.click()
                self.wait_for(lambda: self.window.operation is None)
                self.assertEqual(write.call_args.args[:4], ("stt", sst.view, 2, replace(recognition, threads=8)))

            controls, jevos = self.window.decision_controls, self.window.routed_jevos
            self.window.navigation.show_page(controls)
            self.assertFalse(controls.backend.isVisible())
            self.assertEqual(jevos.form.settings(), decision)
            jevos.follow.setChecked(True)
            controls.enabled.setChecked(True)
            controls.save.click()
            loaded = read_settings(app.decision_path, self.settings.assets)
            self.assertEqual(loaded.routed[node], WORKER_DEFAULT)
            self.assertEqual(loaded.backend, "cpu")
            self.assertTrue(loaded.enabled)
            with patch.object(app.placement, "snapshot", return_value={}):
                self.window.refresh_model_settings()
                controls.enabled.setChecked(False)
                controls.save.click()
                self.assertFalse(read_settings(app.decision_path, self.settings.assets).enabled)
            self.assertEqual(read_settings(app.decision_path, self.settings.assets).routed[node], WORKER_DEFAULT)
            for route in (sst_route, jevos_route):
                route.setCurrentIndex(route.findData("local"))
            self.window.routing.save.click()
            self.assertTrue(controls.backend.isVisible())
            self.window.navigation.show_page(self.window.sst_page)
            self.assertTrue(self.window.dictation.model.isVisible())
            self.assertEqual(self.window.dictation.model.currentData(), "multilingual")

    def test_cloud_tab_saves_profile_and_next_call_uses_session_selection(self):
        from voice_harness.session_view import ConfigureSession

        controls = self.window.cloud
        controls.name.setText("Fixture reply")
        controls.stream.setChecked(False)
        controls.save()
        application = self.window.application
        model_id = controls.saved.currentData()
        self.assertFalse(application.sessions.models()[model_id].api().stream)
        controls.test.click()
        self.assertIs(self.window.navigation.current_page, self.window.chat_page)
        self.assertEqual(self.window.sessions.current.title, "Cloud model test")
        dialog = ConfigureSession(application, self.window.sessions.current, self.window)
        self.assertEqual(dialog.choice.currentData(), (model_id, None))
        with patch("voice_harness.application.CallOperation", return_value=lambda *_: "Call ended.") as factory:
            self.window.start.click()
            self.wait_for(lambda: self.window.operation is None)
        session = factory.call_args.kwargs["session"].session
        self.assertEqual(session.config.model.name, "Fixture reply")
        self.assertFalse(session.config.model.api().stream)

    def test_completion_tab_uses_the_selected_model_and_remembers_settings(self):
        from voice_harness.completion import CompletionResult

        local = Offer("completion", "fixture-original", "cpu")
        other = Offer("completion", "fixture-alternate", "cpu")
        page, application = self.window.completion, self.window.application

        def complete(offer, request, stop, report):
            report("text", "<b>fixture answer</b>")
            return CompletionResult("<b>fixture answer</b>", 0.1)

        with (patch.object(application, "completion_models", return_value=((local, other), "")),
              patch.object(application.completion, "resources", return_value=(0, 0)),
              patch.object(application.completion, "generate", side_effect=complete) as generate):
            self.window.navigation.show_page(page)
            page.refresh_catalogue()
            page.model.setCurrentIndex(1)
            page.temperature.setValue(0.55)
            page.prompt_limit.setValue(262144)
            page.timeout_seconds.setValue(1200)
            page.save_generation.click()
            page.model.setCurrentIndex(0)
            self.assertEqual(page.temperature.value(), 0.1)
            page.model.setCurrentIndex(1)
            self.assertEqual(page.temperature.value(), 0.55)
            self.assertEqual(page.prompt_limit.value(), 262144)
            self.assertEqual(page.timeout_seconds.value(), 1200)
            page.user.setPlainText("Fixture prompt")
            page.send.click()
            self.wait_for(lambda: page.job is None)
        self.assertEqual(generate.call_args.args[0], other)
        self.assertEqual(generate.call_args.args[1].generation.temperature, 0.55)
        self.assertEqual(generate.call_args.args[1].generation.timeout_seconds, 1200)
        self.assertIn("<b>fixture answer</b>", page.output.toPlainText())

    def test_routing_saves_the_completion_destination_and_updates_the_model_list(self):
        from voice_harness.placement import LOCAL

        self.close_window()
        office, speech = str(uuid4()), str(uuid4())
        peers = [{"id": ident, "name": name, "url": f"http://127.0.0.1:{port}", "key": "1" * 64,
                  "capabilities": kinds}
                 for ident, name, port, kinds in ((office, "Office PC", 18771, ["tts", "completion"]),
                                                  (speech, "Speech PC", 18772, ["tts"]))]
        (self.settings.local / "node-peers.json").write_text(json.dumps(peers), "utf-8")
        self.open_window()
        app, routing, page = self.window.application, self.window.routing, self.window.completion
        local_model = Offer("completion", "local-model", "cpu")
        office_model = Offer("completion", "office-model", "vulkan")
        rows = {LOCAL: Candidate("Local", NodeStatus(app.placement.identity.ident, "Local",
                                                    (local_model,), (), (), None, None, None)),
                office: Candidate("Office PC", NodeStatus(office, "Office PC", (office_model,), (), (),
                                                          None, None, None)),
                speech: Candidate("Speech PC", NodeStatus(speech, "Speech PC", (), (), (), None, None, None))}
        with patch.object(app.placement, "snapshot", return_value=rows):
            self.window.navigation.show_page(page)
            self.assertEqual(page.model.currentData(), local_model)
            self.window.navigation.show_page(routing)
            control = routing.choices["completion"]
            self.assertEqual(control.findData(speech), -1)
            self.assertIn("Text completion · not approved for this caller", routing.nodes.text())
            self.assertNotEqual(control.findData(office), -1)
            control.setCurrentIndex(control.findData(office))
            self.assertEqual(page.model.currentData(), local_model)
            routing.save.click()
            self.assertEqual(app.placement.routes["completion"], office)
            self.assertEqual(json.loads(app.placement.path.read_text("utf-8"))["completion"], office)
            self.window.navigation.show_page(page)
            self.assertIn("Office PC", page.route_label.text())
            self.assertEqual(page.model.currentData(), office_model)

            rows[office] = replace(rows[office], status=replace(rows[office].status, offers=()))
            page.refresh_catalogue()
            self.assertFalse(page.send.isEnabled())
            self.assertEqual(page.status.text(), "Office PC advertises no text completion models.")

    def test_phone_uses_desktop_call_slot_with_an_unresolved_delivery(self):
        self.window.enable_phone("http://127.0.0.1:8768", PhonePairing())
        self.state.claim_delivery("prior")

        def operation(worker, stop):
            worker.report("stage", "Fixture phone call")
            stop.wait(2)
            return "Done"

        phone = PhoneAudio("rtc")
        with patch("voice_harness.application.CallOperation", return_value=operation) as factory:
            self.window.application.start_call(phone)
            self.wait_for(lambda: any(item.get("text") == "Fixture phone call" for item in phone.events))
            self.assertIs(factory.call_args.kwargs["phone"], phone)
            self.assertTrue(any(item.get("label") == "Earlier delivery unconfirmed" for item in phone.events))
            self.assertFalse(self.window.start.isEnabled())
            self.assertEqual(self.window.operation.label, "Call")
            duplicate = PhoneAudio("ptt")
            self.window.application.start_call(duplicate)
            self.wait_for(duplicate.finished.is_set)
            self.assertIn("busy", duplicate.events[-1]["text"])
            phone.disconnect()
            self.window.application.stop(phone)
            self.wait_for(phone.finished.is_set)
            self.wait_for(lambda: self.window.operation is None)
        self.assertEqual(phone.events[-1]["text"], "Call stopped.")
        self.assertFalse(self.window.start.isEnabled())
        self.window.application.acknowledge_delivery()
        self.wait_for(lambda: self.window.start.isEnabled())
        self.assertTrue(self.window.start.isEnabled())

    def test_phone_pairing_pin_can_be_edited(self):
        pairing = PhonePairing()
        origin = "http://127.0.0.1:8768"
        page = self.window.enable_phone(origin, pairing, show_receiver=False)
        pin, link = page.findChildren(QLineEdit)
        apply = page.findChild(QPushButton)
        original = pairing.pin
        self.assertEqual(pin.text(), original)
        self.assertFalse(pin.isReadOnly())

        pin.setText("ABC")
        apply.click()
        self.assertEqual(pairing.pin, original)
        self.assertTrue(link.text().endswith(original))

        pin.setText("0420")
        apply.click()
        self.assertEqual(pairing.pin, "0420")
        self.assertEqual(link.text(), origin + "/#code=0420")

    def test_nodes_opens_selected_host_playback_in_browser(self):
        peer = {"HostName": "Office PC", "DNSName": "office-pc.example.ts.net.", "Online": True}
        presence = SimpleNamespace(refresh=lambda: None, snapshot=lambda: (True, ((False, peer),)))
        panel = NodesPanel(None, lambda: "Local processing", lambda: None, presence=presence)
        self.addCleanup(panel.close_polling)
        self.assertFalse(panel.open_playback.isEnabled())
        panel.table.selectRow(0)
        with patch("voice_harness.nodes.QDesktopServices.openUrl", return_value=True) as open_url:
            panel.open_playback.click()
            self.assertEqual(open_url.call_args.args[0].toString(), "https://office-pc.example.ts.net/listen")
        peer["Online"] = False
        panel.render()
        self.assertEqual(panel.table.currentRow(), 0)
        self.assertFalse(panel.open_playback.isEnabled())

    def test_phone_playback_destination_is_saved_and_applied_to_new_calls(self):
        page = self.window.enable_phone("http://127.0.0.1:8768", PhonePairing())
        output = page.findChild(QComboBox)
        self.assertEqual(output.currentData(), "phone")
        output.setCurrentIndex(output.findData("desktop"))
        self.assertEqual(self.settings.load_phone_output(), "desktop")

        phone = PhoneAudio("rtc")
        with patch("voice_harness.application.CallOperation", return_value=lambda *_: "Done") as factory:
            self.window.application.start_call(phone)
            self.assertIs(factory.call_args.kwargs["phone"], phone)
            self.assertTrue(factory.call_args.kwargs["desktop_phone_output"])
            self.assertFalse(factory.call_args.args[1].interrupt)
            self.wait_for(lambda: self.window.operation is None)

    def test_phone_call_uses_selected_receiver_and_reports_disconnect(self):
        ident = "65860c36-3982-4c35-b7f9-02e0b0051938"
        receiver = PlaybackReceiver(ident, "Laptop", "100.64.1.9")
        self.window.application.save_phone_output(f"receiver:{ident}")
        gateway = SimpleNamespace(receivers=lambda: () if receiver.closed.is_set() else (receiver,),
                                  receiver=lambda key: receiver if key == ident else None)
        self.window.application.attach_phone(gateway)
        page = self.window.enable_phone("http://127.0.0.1:8768", PhonePairing())
        button = next(button for button in page.findChildren(QPushButton) if button.text() == "Open playback receiver")
        with patch("voice_harness.phone_view.QDesktopServices.openUrl", return_value=True) as open_url:
            button.click()
            self.assertEqual(open_url.call_args.args[0].toString(), "http://127.0.0.1:8768/listen")
        phone = PhoneAudio("rtc")

        def operation(_worker, stop):
            stop.wait(2)
            return "Done"

        with patch("voice_harness.application.CallOperation", return_value=operation) as factory:
            self.window.application.start_call(phone)
            self.assertIs(factory.call_args.kwargs["receiver"], receiver)
            self.assertFalse(factory.call_args.args[1].interrupt)
            receiver.disconnect()
            self.wait_for(lambda: self.window.operation is None)
        self.assertIn("Laptop playback disconnected", phone.events[-1]["text"])

        next_call = PhoneAudio("ptt")
        self.window.application.start_call(next_call)
        self.assertTrue(next_call.finished.is_set())
        self.assertIn("Choose another output", next_call.events[-1]["text"])

    def test_sst_residency_toggle_saves_and_applies_to_next_call(self):
        self.window.navigation.show_page(self.window.sst_page)
        controls = self.window.dictation
        self.assertTrue(controls.stt_on_demand.isChecked())
        self.assertTrue(controls.stt_idle.isEnabled())
        controls.stt_idle.setValue(42)
        controls.stt_on_demand.setChecked(False)
        self.assertFalse(controls.stt_idle.isEnabled())
        with patch.object(self.window.application.harness.models, "set_recognition_idle") as apply_idle:
            self.window.save.click()
            apply_idle.assert_called_once_with(None)
        saved, _ = self.settings.load_sst()
        self.assertFalse(saved.stt_on_demand)
        self.assertEqual(saved.stt_idle, 42)

        with patch("voice_harness.application.CallOperation", return_value=lambda *_: "Call ended.") as call:
            self.window.start.click()
            self.assertFalse(call.call_args.args[1].stt_on_demand)
            self.assertFalse(self.window.operation.recognition_on_demand)
            self.assertIn("resident STT", self.window.operation.profile.basis)
            self.wait_for(lambda: self.window.operation is None)
            controls.stt_on_demand.setChecked(True)
            self.assertTrue(controls.stt_idle.isEnabled())
            self.assertEqual(controls.stt_idle.value(), 42)
            self.assertIn("Unsaved SST changes", self.window.sst_status.text())
            self.window.start.click()
            self.assertFalse(call.call_args.args[1].stt_on_demand)
            self.wait_for(lambda: self.window.operation is None)
            self.window.save.click()
            self.window.start.click()
            self.assertTrue(call.call_args.args[1].stt_on_demand)
            self.assertTrue(self.window.operation.recognition_on_demand)
            self.assertIn("on-demand STT", self.window.operation.profile.basis)
            self.wait_for(lambda: self.window.operation is None)

    def test_fluid_device_choice_persists_and_selects_the_next_call(self):
        controls = self.window.dictation
        self.assertFalse(controls.stt_backend.isEnabled())
        controls.model.setCurrentIndex(controls.model.findData("fluid-speech-pro"))
        self.assertTrue(controls.stt_backend.isEnabled())
        self.assertEqual(controls.stt_backend.currentData(), "cpu")
        controls.stt_backend.setCurrentIndex(controls.stt_backend.findData("vulkan"))
        self.window.save.click()
        self.assertEqual(self.settings.load_sst()[0].stt_backend, "vulkan")
        with patch("voice_harness.application.CallOperation", return_value=lambda *_: "Call ended.") as call:
            self.window.start.click()
            self.assertEqual(call.call_args.args[1].stt_backend, "vulkan")
            self.assertEqual(self.window.operation.models[0].configuration[-1], "vulkan")
            self.wait_for(lambda: self.window.operation is None)
            controls.stt_backend.setCurrentIndex(controls.stt_backend.findData("cpu"))
            self.window.save.click()
            self.window.start.click()
            self.assertEqual(call.call_args.args[1].stt_backend, "cpu")
            self.assertEqual(self.window.operation.models[0].configuration[-1], "cpu")
            self.wait_for(lambda: self.window.operation is None)
        controls.model.setCurrentIndex(controls.model.findData("german"))
        self.assertFalse(controls.stt_backend.isEnabled())
        self.assertEqual(controls.settings().stt_backend, "cpu")

    def test_tts_device_applies_to_preview_and_saved_call_voice(self):
        self.assertEqual(self.window.tts.backend.currentData(), "cpu")
        self.window.tts.backend.setCurrentIndex(self.window.tts.backend.findData("cuda"))
        self.assertIn("Unsaved TTS changes", self.window.tts.active.text())
        self.assertIn("CPU", self.window.tts.active.text())
        with patch("voice_harness.application.preview_voice", return_value="Fixture preview.") as preview:
            self.window.start_preview()
            self.wait_for(lambda: self.window.operation is None)
            self.assertEqual(preview.call_args.args[1].backend, "cuda")
            self.assertIs(preview.call_args.args[0], self.settings.synthesis)

        with patch("voice_harness.application.CallOperation", return_value=lambda *_: "Call ended.") as call:
            self.window.save.click()
            self.assertEqual(self.settings.load_tts().backend, "cpu")
            with patch.object(self.settings, "save_tts", side_effect=OSError):
                self.window.tts.save.click()
            self.assertIn("Could not save TTS settings", self.window.status.text())
            self.window.start.click()
            self.assertEqual(call.call_args.args[2].backend, "cpu")
            self.wait_for(lambda: self.window.operation is None)
            self.window.tts.save.click()
            self.assertEqual(self.settings.load_tts().backend, "cuda")
            self.assertIn("GPU (CUDA)", self.window.tts.active.text())
            self.assertNotIn("Unsaved", self.window.tts.active.text())
            self.window.close()
            self.window = Window(Application(self.settings, Harness(State(self.settings.local))))
            self.window.start.click()
            self.assertEqual(call.call_args.args[2].backend, "cuda")
            self.assertEqual(self.window.operation.models[-1].configuration[-1], "cuda")
            self.wait_for(lambda: self.window.operation is None)
        self.window.tts.backend.setCurrentIndex(self.window.tts.backend.findData("cpu"))
        self.window.tts.save.click()
        self.assertEqual(self.settings.load_tts().backend, "cpu")

    def test_playback_and_model_tabs_save_independent_changes(self):
        self.window.playback.speed.setValue(112)
        self.window.playback.mute.setChecked(True)
        self.window.dictation.threads.setValue(2)
        self.window.tts.backend.setCurrentIndex(self.window.tts.backend.findData("cuda"))
        self.window.tts.save.click()
        self.assertFalse(self.settings.load_output().muted)
        self.assertEqual(self.settings.load_sst()[0].threads, 4)
        self.window.save.click()
        self.assertEqual(self.settings.load_sst()[0].threads, 2)
        self.assertFalse(self.settings.load_output().muted)
        self.window.playback.save.click()
        self.assertEqual(self.settings.load_tts().backend, "cuda")
        self.window.close()
        self.window = Window(Application(self.settings, Harness(State(self.settings.local))))
        self.assertTrue(self.window.playback.mute.isChecked())
        self.assertEqual(self.window.playback.speed.value(), 112)
        self.assertEqual(self.window.dictation.threads.value(), 2)
        self.assertEqual(self.window.tts.backend.currentData(), "cuda")

    def test_save_disables_jevos_during_a_call_and_across_restart(self):
        controls = self.window.decision_controls
        bundle = Path(controls.directory.text())
        (bundle / "model").mkdir(parents=True)
        (bundle / "model/openvino_model.xml").touch()
        (bundle / "jev.exe").touch()
        controls.enabled.setChecked(True)
        controls.save.click()
        self.assertTrue(self.window.decision_poll.isActive())
        self.assertTrue(self.window.heatmap.isVisible())
        release = Event()

        def operation(worker, stop):
            if not release.wait(2):
                return "Fixture timed out"
            for number in range(3):
                message = Message(str(number), "Hannah", f"Reply {number}")
                worker.report("message", message)
                worker.report("completed_message", message)
            return "Call ended."

        with patch("voice_harness.application.CallOperation", return_value=operation), \
                patch.object(self.window.application.decisions, "observe") as observe, \
                patch.object(self.window.application.decisions.history, "latest") as latest:
            self.window.start.click()
            controls.questions.clear()
            controls.enabled.setChecked(False)
            controls.save.click()
            self.assertEqual(self.window.decision_status.text(), "Jevos disabled")
            self.assertFalse(self.window.decision_poll.isActive())
            self.assertFalse(self.window.heatmap.isVisible())
            release.set()
            self.wait_for(lambda: self.window.operation is None)
            self.assertEqual(self.window.status.text(), "Call ended.")
            self.assertEqual(self.window.chat_view.entries["2"][2].text(), "Reply 2")
            observe.assert_not_called()
            latest.assert_not_called()
        self.assertFalse(any(row[1] == CAPABILITY for row in self.window.application.harness.queue.recent()))

        self.window.close()
        with patch("voice_harness.decisions.installation") as installation:
            restarted = Window(Application(self.settings, Harness(State(self.settings.local))))
            self.addCleanup(restarted.close)
            self.assertFalse(restarted.decision_controls.enabled.isChecked())
            self.assertTrue(restarted.decision_controls.questions.toPlainText())
            self.assertFalse(restarted.decision_poll.isActive())
            installation.assert_not_called()

    def test_jevos_gpu_device_saves_independently_of_enablement(self):
        controls = self.window.decision_controls
        self.assertFalse(controls.enabled.isChecked())
        self.assertTrue(controls.backend.isEnabled())
        controls.backend.setCurrentIndex(controls.backend.findData("vulkan"))
        controls.save.click()
        self.assertFalse(self.window.application.decisions.settings.enabled)
        self.assertEqual(self.window.application.decisions.settings.backend, "vulkan")
        self.assertFalse(self.window.decision_poll.isActive())
        self.window.close()
        self.window = Window(Application(self.settings, Harness(State(self.settings.local))))
        controls = self.window.decision_controls
        self.assertEqual(controls.backend.currentData(), "vulkan")
        self.assertFalse(controls.enabled.isChecked())
        self.assertIn("Off · GPU (Vulkan)", controls.status.text())
        controls.enabled.setChecked(True)
        with patch("voice_harness.decisions.vulkan_installation") as validate:
            controls.save.click()
            validate.assert_called_once_with(self.window.application.decisions.vulkan_directory)
        self.assertTrue(self.window.application.decisions.settings.enabled)
        self.assertTrue(self.window.decision_poll.isActive())
        controls.enabled.setChecked(False)
        controls.save.click()
        self.assertEqual(self.window.application.decisions.settings.backend, "vulkan")
        self.assertFalse(self.window.decision_poll.isActive())

    def test_jevos_enablement_saves_independently_of_placement(self):
        controls = self.window.decision_controls
        route = self.window.routing.choices["decision"]
        route.setCurrentIndex(route.findData("auto"))
        self.window.routing.save.click()
        controls.enabled.setChecked(True)
        controls.save.click()
        self.assertTrue(self.window.application.decisions.settings.enabled)
        controls.enabled.setChecked(False)
        controls.save.click()
        self.wait_for(lambda: self.window.application.decisions.stopped)
        self.assertFalse(self.window.application.decisions.settings.enabled)
        self.assertEqual(self.window.application.placement.routes["decision"], "auto")

    def test_clone_progress_and_explicit_tts_selection(self):
        release = Event()
        ident = "c" * 32

        def clone(library, recipe, worker, stop):
            worker.report("progress", 1, 2, "reference clips prepared")
            if not release.wait(2):
                return "Fixture timed out"
            worker.report("stage", "Encoding the local voice profile")
            destination = library.presets / ident
            destination.mkdir(parents=True)
            (destination / "voice.safetensors").write_bytes(b"fixture")
            (destination / "recipe.json").write_text(json.dumps({
                "name": recipe.name, "samples": recipe.samples, "temperature": 0.45,
            }), encoding="utf-8")
            worker.report("cloned", ident)
            return Outcome("Voice preset saved.")

        with patch("voice_harness.application.build_preset", side_effect=clone):
            self.window.cloning.clone_requested.emit(Recipe("Fixture", ("a.wav", "b.wav")))
            try:
                self.assertTrue(self.window.progress.isVisible())
                self.assertFalse(self.window.start.isEnabled())
                self.wait_for(lambda: self.window.progress.value() == 1)
                self.assertEqual(self.window.progress.maximum(), 2)
                self.assertEqual(self.window.progress.accessibleName(), "1 of 2 reference clips prepared")
            finally:
                release.set()
            self.wait_for(lambda: self.window.operation is None)

        self.assertEqual(self.window.tts.settings().preset, ident)
        self.assertEqual(self.window.application.voice.preset, "alba")
        self.window.navigation.show_page(self.window.tts_page)
        self.window.tts.save.click()
        self.assertEqual(self.settings.load_tts().preset, ident)
        self.window.tts.model.setCurrentIndex(self.window.tts.model.findData("7m"))
        self.assertEqual(self.window.tts.voice.count(), 1)
        self.assertEqual(self.window.tts.settings().preset, "alba")

        def preview(_directory, playback, _text, worker, stop):
            self.assertEqual(playback.model, "7m")
            return "Voice preview finished."

        with patch("voice_harness.application.preview_voice", side_effect=preview) as run:
            self.window.tts.preview.click()
            self.wait_for(lambda: self.window.operation is None)
            run.assert_called_once()
        self.assertEqual(self.window.status.text(), "Voice preview finished.")
        self.assertEqual(self.settings.load_tts().preset, ident)

    def test_uncertain_delivery_pauses_call_across_window_restart(self):
        def operation(worker, stop):
            self.state.claim_delivery("turn")
            raise VoiceError("Delivery is uncertain.")

        with patch("voice_harness.application.CallOperation", return_value=operation):
            self.window.start.click()
            self.wait_for(lambda: self.window.operation is None)
        self.assertFalse(self.window.start.isEnabled())
        self.assertTrue(self.window.delivery.isVisible())
        self.window.close()

        self.window = Window(Application(self.settings, Harness(State(self.settings.local))))
        self.window.show()
        self.assertIn("uncertain", self.window.status.text())
        self.assertFalse(self.window.start.isEnabled())
        self.window.review.click()
        self.assertIsNone(self.state.pending_delivery())
        self.assertTrue(self.window.start.isEnabled())
