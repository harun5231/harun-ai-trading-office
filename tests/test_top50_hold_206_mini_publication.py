"""Release safeguards for the fixed #2132 runtime, no registry or provider access."""
import ast
import json
import tempfile
import types
import unittest
from unittest.mock import patch
from pathlib import Path

from scripts import publish_top50_hold_206_mini as publisher
from scripts import prepare_mini_dialogue_runtime as standard
from tests.test_agent_dialogue_service import request as fixture_request


def service_module(source):
    module = types.ModuleType("agent.dialogue_service_offline_fixture")
    module.__package__ = "agent"
    exec(compile(source, publisher.SERVICE, "exec"), vars(module))
    return module


def top50_request(service):
    reply = "ETHUSDT. Harga acuan 3211.45. Struktur masih perlu dinilai."
    turns = [{"role": "user", "text": "Tinjau setup ETHUSDT."},
             {"role": "assistant", "text": reply, "complete": True}]
    identity = {"operation": "2026-12-10:robot-v9:0:analysis-v9:ETHUSDT", "request_sha256": "d" * 64,
                "reply_sha256": publisher.digest(reply.encode()), "phase": "ANALYSIS",
                "transcript_sha256": publisher.digest(service.canonical(turns).encode())}
    return {"phase": "ANALYSIS", "analysis_snapshot": True, "reply": reply, "reply_sha256": identity["reply_sha256"],
            "request_id": publisher.digest(service.canonical(identity).encode()),
            "conversation_context": {"native_operation": identity["operation"],
                                     "native_request_sha256": identity["request_sha256"], "turns": turns},
            "market_context": {"symbol": "ETHUSDT", "mark_price": "3211.45"}}

class PublicationScopeTests(unittest.TestCase):
    def test_exact_stage_overlays(self):
        files = publisher.inputs()
        self.assertEqual(set(files), set(publisher.AFTER) - {"agent/native_prompt_composition.py"})
        self.assertEqual({path: publisher.digest(data) for path,data in files.items()},
                         {path: publisher.AFTER[path] for path in files})

    def test_structure_successor_changes_only_reviewed_analysis_guards(self):
        [candidate_path] = publisher.discussion_structure_inputs()
        self.assertEqual(candidate_path, publisher.SERVICE)
        active = publisher.inputs()[candidate_path].decode()
        candidate = publisher.discussion_structure_inputs()[candidate_path].decode()
        active_functions, successor_functions = ({node.name: ast.get_source_segment(source, node)
            for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)} for source in (active, candidate))
        for name in ("_without_discussion_structure", "_number_values"):
            candidate = candidate.replace(successor_functions[name], active_functions[name], 1)
        candidate = candidate.replace(successor_functions["prepare_analysis_decision"] + "\n\n\n", "", 1)
        candidate = candidate.replace("value = prepare_analysis_decision({'action':decision.action,",
                                      "value = validate_decision({'action':decision.action,", 1)
        self.assertEqual(candidate, active)
        publication = publisher.DISCUSSION_STRUCTURE
        self.assertEqual(publication.before, publisher.AFTER)
        self.assertEqual(publication.after, {**publication.before,
                         candidate_path: publisher.digest(publisher.discussion_structure_inputs()[candidate_path])})
        self.assertEqual(publication.after[candidate_path], publisher.TERRA_V1.before[candidate_path])

    def test_login_mini_binds_the_installed_chart_parent_and_unmodified_compose_history(self):
        original, deployed, p = publisher.TERRA_V1, publisher.TERRA_V2, publisher.TERRA
        self.assertEqual(original.parent_id, "sha256:36257872f68b81d92d4af116f5b4b266fbc413e5469a10f1053fd4465dc0f9d3")
        self.assertEqual(original.parent_revision, "06273d79cf03c93a82d49ee95d151a23a4eec9ef")
        self.assertEqual(deployed.name, "TOP50_DIALOGUE_TERRA_V2")
        self.assertEqual(deployed.parent_id, "sha256:1dc6fadc31605869c5806870e8547f368a92929ff6740a22da0f93506a10735d")
        self.assertEqual(deployed.parent_revision, "8e613bd5a7605375f87b58bcd49cd811bf838f33")
        self.assertEqual(deployed.evidence, dict(model="gpt-6.1-terra", parent_activation_run=48983842784))
        self.assertEqual(deployed.before, original.after)
        tp = publisher.TERRA_V3
        self.assertEqual(tp.name, "TOP50_DIALOGUE_TERRA_V3")
        self.assertEqual(tp.parent_id, "sha256:32fc527258c2cb5e178e1763af8dd4bab0ad6ab11763b86dd48b177e18976d82")
        self.assertEqual(tp.parent_revision, "e8ea3b84eda7c76c6fcfda2d88b29ad8e4fc3657")
        self.assertEqual(tp.evidence, dict(model="gpt-6.1-terra", parent_activation_run=49052658714))
        self.assertEqual(tp.before, deployed.after)
        self.assertEqual(tp.after[publisher.SERVICE], "472714228ad9382311bd1e746a65c7ff6c4c3f5e6d3459d74a006a45d0113df7")
        self.assertEqual(tp.after[publisher.LLM], "3ee5526790acc13a8ebf6129bf4476921a48b9b27a1a4727ba938148948135ab")
        quota = publisher.TERRA_V4
        self.assertEqual(quota.name, "TOP50_DIALOGUE_TERRA_V4")
        self.assertEqual(quota.parent_id, "sha256:d7d00355315b12ef441671f83634c62c06e61891d897450a21cac8145622078d")
        self.assertEqual(quota.parent_revision, "6868f2aefb3d0278016bcd81b74f75452e3999bf")
        self.assertEqual(quota.evidence, dict(model="gpt-6.1-terra", parent_activation_run=49057728323))
        self.assertEqual(quota.before, tp.after)
        self.assertEqual(quota.after[publisher.SERVICE], "066700c28e2943bb638dfc57f4697c7ec444b65ebd45fdce716ded501d58b041")
        self.assertEqual(quota.after[publisher.LLM], "078c133ab8c52d2895df394ded87ad85049b882bdf85c77eabf8b620e3272d7b")
        entry_sl = publisher.TERRA_V5
        self.assertEqual(entry_sl.name, "TOP50_DIALOGUE_TERRA_V5")
        self.assertEqual(entry_sl.parent_id, "sha256:0c84dfc84c4a84198867b73e367b7ca4bfe7155ed83be19e0552a2b5ffc5509f")
        self.assertEqual(entry_sl.parent_revision, "31fd33ad07b9c41fbbd7c7ee9b641cec5080e741")
        self.assertEqual(entry_sl.evidence, dict(model="gpt-6.1-terra", parent_activation_run=49215230816))
        self.assertEqual(entry_sl.before, quota.after)
        self.assertEqual(publisher.digest(standard.build_terra_v4_source()), entry_sl.before[publisher.SERVICE])
        advisory = publisher.TERRA_V6
        self.assertEqual(advisory.name, "TOP50_DIALOGUE_TERRA_V6")
        self.assertEqual(advisory.parent_id, "sha256:e4e87f77094f0ca5e82d042aa6defa54282728d6703be413c833f2d81bee8192")
        self.assertEqual(advisory.parent_revision, "25f23441416c288016e813e82ec62f3d9deccc9f")
        self.assertEqual(advisory.evidence, dict(model="gpt-6.1-terra", parent_activation_run=49438206745))
        self.assertEqual(advisory.before, entry_sl.after)
        self.assertEqual(publisher.digest(standard.build_terra_v5_source()), advisory.before[publisher.SERVICE])
        self.assertEqual(advisory.after[publisher.SERVICE], "0d92372707953ac4782c623ec6430f4182ee93a3e3738e1b695ca1ad52f4831f")
        self.assertEqual(advisory.after[publisher.LLM], "2eeb1dbe73beacad96ba921145248fcd245e66e42912b18aa74a407915f6282c")
        charts = publisher.TERRA_V8
        self.assertEqual(charts.name, "TOP50_DIALOGUE_TERRA_V8")
        self.assertEqual(charts.parent_id, "sha256:07e04fdafe2958cb3b9bb08c7c8997355110b1dd6daf674049b3dcaa674b80d7")
        self.assertEqual(charts.parent_revision, "74028922b7e1462573b792061d6153df960e2f9c")
        self.assertEqual(charts.evidence, dict(model="gpt-6.1-terra", parent_activation_run=49456946651))
        self.assertEqual(charts.before, advisory.after)
        self.assertEqual(publisher.digest(standard.build_terra_v6_source()), charts.before[publisher.SERVICE])
        self.assertEqual(charts.after[publisher.SERVICE], "27fc0bed2405ea76227c1d46eeb2fa8cc2c0a0c9567a3f829d623bba75b9086f")
        self.assertEqual(charts.after[publisher.LLM], "8c12e8310d9208873418edb9f55f8d297e76ecccf3be834c6e27da97c76da5dd")
        self.assertEqual(p.name, "TOP50_DIALOGUE_TERRA_V9")
        self.assertEqual(p.parent_id, "sha256:f3eb2c61953de0ff1609be69662ef27a53f75d3a4ead3be18849091d380fa6b4")
        self.assertEqual(p.parent_revision, "0b4a395e9e61049fcfc9a01bd009d3cad72fdd4d")
        self.assertEqual(p.evidence, dict(model="gpt-6.1-terra", parent_activation_run=49518123255))
        self.assertEqual(p.before, charts.after)
        prior_service = standard.build_terra_v8_source()
        self.assertEqual(publisher.digest(prior_service), p.before[publisher.SERVICE])
        v9_service = prior_service.replace(p.before[publisher.LLM].encode(), p.after[publisher.LLM].encode(), 1)
        self.assertEqual(publisher.digest(v9_service), p.after[publisher.SERVICE])
        v9, p = p, publisher.LOGIN_MINI
        self.assertEqual(p.name, "TOP50_DIALOGUE_LOGIN_MINI")
        self.assertEqual(p.tag, "dialogue-top50-login-mini")
        self.assertEqual((p.base, p.parent_revision), (v9.base, v9.parent_revision))
        self.assertEqual(p.before, charts.after)
        self.assertNotEqual(p.before, v9.after)
        self.assertEqual(p.evidence, dict(model="gpt-5.4-mini", parent_activation_run=49518123255))
        files = publisher.login_mini_inputs()
        expected = prior_service.replace(p.before[publisher.LLM].encode(), p.after[publisher.LLM].encode(), 1)
        old_receipt = b"api.get('model') in (OpenAIDialogue.model,'gpt-5-mini')"
        read_receipt = b"api.get('model') in (OpenAIDialogue.model,'gpt-5-mini','gpt-6.1-terra')"
        self.assertEqual(files[publisher.SERVICE], expected.replace(old_receipt, read_receipt, 1))
        self.assertEqual(files[publisher.SERVICE].count(read_receipt), 1)
        self.assertEqual(set(files), {publisher.SERVICE, publisher.LLM, publisher.BRIDGE, publisher.CONTRACT_PATH})
        self.assertEqual(p.after, {**p.before, **{path: publisher.digest(raw) for path, raw in files.items()}})
        self.assertTrue(all(p.before[path] != p.after[path] for path in files))
        self.assertEqual(files[publisher.SERVICE], standard.build_source())
        old_service = standard.build_terra_v3_source()
        self.assertEqual(publisher.digest(old_service), tp.after[publisher.SERVICE])
        old_service = old_service.replace(tp.after[publisher.LLM].encode(), tp.before[publisher.LLM].encode())
        self.assertEqual(files[publisher.SERVICE].count(p.after[publisher.LLM].encode()), 1)
        self.assertEqual(files[publisher.SERVICE].count(b"self.model.bind_operation(current_id,request['phase'])"), 2)
        self.assertIn(b'.quota_operation(', files[publisher.SERVICE])
        self.assertEqual(publisher.digest(old_service), deployed.after[publisher.SERVICE])
        self.assertEqual(p.after["agent/native_prompt_composition.py"],
                         publisher.DISCUSSION_STRUCTURE.after["agent/native_prompt_composition.py"])
        contract_bytes = (publisher.ROOT / "deploy/neurobro-dialogue.contract.json").read_bytes()
        contract = json.loads(contract_bytes)
        self.assertEqual(contract["model"], "gpt-5.4-mini")
        self.assertEqual(p.contract, publisher.digest(contract_bytes))
        self.assertEqual(v9.contract, original.after[publisher.CONTRACT_PATH])
        self.assertEqual(p.before[publisher.CONTRACT_PATH], v9.contract)
        self.assertEqual(files[publisher.CONTRACT_PATH], contract_bytes)
        self.assertEqual(publisher.digest(files[publisher.BRIDGE].replace(b"gpt-5.4-mini", b"gpt-6.1-terra")),
                         charts.after[publisher.BRIDGE])
        self.assertEqual(p.after[publisher.BRIDGE], publisher.digest((publisher.ROOT / publisher.BRIDGE).read_bytes()))
        for field in ("trading_authority", "model_price_authority", "browser_dispatch_authority"):
            self.assertIs(contract[field], False)
        fixture = publisher.smoke_fixture(p)
        self.assertNotIn("gpt-5-mini", fixture)
        self.assertNotIn("gpt-6.1-terra", fixture)
        self.assertEqual(fixture.count("gpt-5.4-mini"), 3)
        self.assertEqual(publisher.smoke_fixture(v9).count("gpt-6.1-terra"), 3)
        for path in (publisher.SERVICE, publisher.LLM, "agent/native_prompt_composition.py"):
            self.assertIn(p.after[path], fixture)
            self.assertIn(original.after[path], publisher.smoke_fixture(original))
            self.assertIn(deployed.after[path], publisher.smoke_fixture(deployed))
            self.assertIn(tp.after[path], publisher.smoke_fixture(tp))
            self.assertIn(quota.after[path], publisher.smoke_fixture(quota))
            self.assertIn(entry_sl.after[path], publisher.smoke_fixture(entry_sl))
            self.assertIn(advisory.after[path], publisher.smoke_fixture(advisory))
            self.assertIn(charts.after[path], publisher.smoke_fixture(charts))
        self.assertIn("gpt-5-mini", publisher.smoke_fixture(publisher.DISCUSSION_STRUCTURE))

    def test_published_client_describes_only_the_live_chart_pair(self):
        from worker.top50_screening import ADVISORY_CSV_PROMPT, prompt

        client = types.ModuleType("agent.published_client")
        client.__package__ = "agent"
        raw = publisher.login_mini_inputs()[publisher.LLM]
        exec(compile(raw, publisher.LLM, "exec"), vars(client))
        current = prompt("EVAAUSDT")
        self.assertNotIn("CSV", current)
        for phase, text in (("COMPOSE_ANALYSIS", current), ("ANALYSIS", "EVAAUSDT SHORT")):
            instructions = client.OpenAIDialogue.instructions(phase, text)
            self.assertNotIn("CSV", instructions)
            self.assertIn("dua chart Binance Futures USDT 1H dan 15M", instructions)
        archived = ADVISORY_CSV_PROMPT.replace("[COIN]", "EVAAUSDT")
        self.assertIn("chart, CSV", client.OpenAIDialogue.instructions("COMPOSE_ANALYSIS", archived))

    def test_login_mini_requires_exact_chart_parent_before_publication(self):
        service = standard.build_source()
        with patch.object(standard, "build_source", return_value=service), \
                patch.object(standard, "build_terra_v8_source", return_value=b"stale parent"):
            with self.assertRaisesRegex(RuntimeError, "LOGIN_MINI_SERVICE_PIN_MISMATCH"):
                publisher.login_mini_inputs()

    def test_retired_terra_cannot_be_published(self):
        with patch.object(publisher, "docker") as docker:
            with self.assertRaisesRegex(RuntimeError, "LOGIN_MINI_PUBLICATION_REQUIRED"):
                publisher.publish({}, publisher.TERRA)
            docker.assert_not_called()

    def test_login_mini_refuses_legacy_oci_contract_label(self):
        p = publisher.LOGIN_MINI
        revision = "1" * 40
        parent = {"RootFS": {"Layers": ["old"]}, "Config": {
            "Env": ["HARUN_SOURCE_COMMIT=" + p.parent_revision],
            "Labels": {**publisher.LABELS, publisher.LOCK: p.parent_revision}}}
        candidate = {"RootFS": {"Layers": ["old", "added"]}, "Config": {
            "Env": ["HARUN_SOURCE_COMMIT=" + revision],
            "Labels": {**publisher.LABELS, publisher.LOCK: revision}}}
        with self.assertRaisesRegex(RuntimeError, "CANDIDATE_LABELS_MISMATCH"):
            publisher.inherited(parent, candidate, revision, p)
        candidate["Config"]["Labels"]["io.harun.agent.contract.sha256"] = p.contract
        publisher.inherited(parent, candidate, revision, p)

    def test_installed_mini_rejects_previously_proven_grammar_and_successor_keeps_price_guard(self):
        service_path = publisher.SERVICE
        before, after = map(service_module, (publisher.inputs()[service_path],
                                              publisher.discussion_structure_inputs()[service_path]))
        fixture_path = Path(__file__).with_name("fixtures") / "mini_wif_compose_structural_numbers_20261126.json"
        for example in json.loads(fixture_path.read_text())["examples"]:
            authored = example["raw_decision"]
            for phase, action in (("COMPOSE_ANALYSIS", "PROMPT"), ("ANALYSIS", "CLARIFY")):
                with self.subTest(phase=phase, operation=example["operation_id"]):
                    self.assertEqual(publisher.digest(authored["question"].encode()), example["question_sha256"])
                    request = {"phase": phase, "reply": example["original_request_evidence"]["reply"],
                               "market_context": {"symbol": "WIFUSDT", "mark_price": "0.1343"}}
                    decision = {**authored, "action": action}
                    with self.assertRaisesRegex(before.DialogueError, "DIALOGUE_PRICE_PROPOSAL_REFUSED"):
                        before.validate_decision(decision, request)
                    accepted = after.validate_decision(decision, request)
                    self.assertEqual(after.validate_web_question(accepted["question"], request), accepted["question"])
                    unsafe = {**decision, "question": decision["question"] + " SL 123456.789."}
                    with self.assertRaisesRegex(after.DialogueError, "DIALOGUE_PRICE_PROPOSAL_REFUSED"):
                        after.validate_decision(unsafe, request)

    def test_grouped_prices_match_exact_source_only(self):
        service = service_module(publisher.discussion_structure_inputs()[publisher.SERVICE])
        request = top50_request(service)
        for price in ("3,211.45", "3.211,45"):
            question = f"Apakah harga acuan {price} masih relevan untuk struktur?"
            with self.subTest(price=price):
                self.assertEqual(service.validate_web_question(question, request), question)
        for price in ("3,211.46", "3.211,451", "3.21,45", "3,211", "3.211", "3,211.45.67", "３,２１１.４５"):
            with self.subTest(price=price), self.assertRaisesRegex(service.DialogueError, "DIALOGUE_PRICE_PROPOSAL_REFUSED"):
                service.validate_web_question(f"Apakah ENTRY {price} layak?", request)
        request["reply"] = "ETHUSDT. Angka acuan 123456789.12."
        for value in ("123,456,789.12", "123.456.789,12"):
            self.assertEqual(service.validate_web_question(f"Apakah angka {value} sesuai sumber?", request),
                             f"Apakah angka {value} sesuai sumber?")

    def test_only_independent_authored_questions_survive_numeric_failure(self):
        service = service_module(publisher.discussion_structure_inputs()[publisher.SERVICE])
        request = top50_request(service)
        first = "Apakah harga acuan 3.211,45 tetap layak setelah konfirmasi struktur?"
        second = "Bagaimana menentukan SL dari titik invalidasi?"
        unsafe = "Saya mengusulkan ENTRY 3.171,5 dan RR 17."
        question = f"{unsafe}\n\n{first} {second} {first} Apakah level tersebut aman?"
        raw = {"action": "CLARIFY", "symbols": ["ETHUSDT"], "question": question}
        with self.assertRaisesRegex(service.DialogueError, "DIALOGUE_PRICE_PROPOSAL_REFUSED"):
            service.validate_decision(raw, request)
        accepted = service.prepare_analysis_decision(raw, request)
        self.assertEqual(accepted, {**raw, "question": first + "\n\n" + second})
        self.assertEqual(service.validate_decision(accepted, request), accepted)
        self.assertEqual(service.validate_web_question(accepted["question"], request), accepted["question"])
        self.assertEqual(raw["question"], question)
        for invalid in ("Apakah ENTRY 3.171,5 baik?", unsafe + " Apakah level tersebut aman?",
                        unsafe + " Berikan rekomendasi quantity. " + second):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(service.DialogueError, "DIALOGUE_PRICE_PROPOSAL_REFUSED"):
                service.prepare_analysis_decision({**raw, "question": invalid}, request)

    def test_authored_assessment_keeps_only_its_intact_conditional_pair(self):
        service = service_module(publisher.discussion_structure_inputs()[publisher.SERVICE])
        request = top50_request(service)
        intro = ("Neurobro, konfirmasi: LIMIT ENTRY $3.211,45 disebut dengan RR 27. "
                 "Harga terakhir 15M/running ~ $3.171,5 (mark $3.211,45).")
        assessment = ("Tolong nilai apakah LIMIT ENTRY $3211.45 layak dipasang sekarang atau perlu adjustment "
                      "harga limit lain agar tetap pakai SL struktural yang kamu sebut.")
        yes = "Jika layak, keluarkan keputusan akhir dalam JSON singkat: COIN, ARAH, ENTRY, TP, SL."
        no = "Jika tidak layak, jelaskan alasan dan rekomendasikan HOLD atau level limit alternatif dengan SL asli."
        for sections in ((intro, assessment, yes, no), (intro, yes, assessment, no),
                         (intro, assessment, yes, no.replace("SL asli", "SL $3.171,5"))):
            raw = {"action": "CLARIFY", "symbols": ["ETHUSDT"], "question": " ".join(sections)}
            with self.subTest(sections=sections), self.assertRaisesRegex(service.DialogueError, "DIALOGUE_PRICE_PROPOSAL_REFUSED"):
                service.validate_decision(raw, request)
            expected = "\n\n".join((assessment, yes, no)) if sections == (intro, assessment, yes, no) else assessment
            result = service.prepare_analysis_decision(raw, request)
            self.assertEqual(result["question"], expected)
            self.assertEqual(service.validate_web_question(expected, request), expected)

    def test_receipt_reuses_prepared_clarification_without_another_model_call(self):
        service = service_module(publisher.discussion_structure_inputs()[publisher.SERVICE])
        request = top50_request(service)
        # Use the full synthetic 400-candle request for service admission.
        context = fixture_request(phase="ANALYSIS", reply=request["reply"])
        request = {**context, **request, "market_context": {**context["market_context"], "symbol": "ETHUSDT"}}
        source = "Bagaimana menentukan SL dari titik invalidasi?"
        calls = []

        def offline_transport(payload):
            calls.append(payload)
            decision = {"action": "CLARIFY", "symbols": ["ETHUSDT"],
                        "question": "ENTRY contoh 987654.123. " + source}
            return {"status": "completed", "output": [{"type": "message", "content": [
                {"type": "output_text", "text": json.dumps(decision)}]}]}

        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            key = base / "model.key"
            key.write_text("synthetic-test-model-key-0123456789")
            key.chmod(0o600)
            memory = service.Memory(base / "agent.sqlite3")
            try:
                model = service.OpenAIDialogue(key, memory, transport=offline_transport)
                engine = service.DialogueEngine(memory, key, model=model)
                result = engine.process(request)
                self.assertEqual(result["decision"]["question"], source)
                self.assertFalse(result["trading_authority"])
                self.assertEqual(engine.process({**request, "deadline_epoch": request["deadline_epoch"] + 1}), result)
                self.assertEqual(len(calls), 1)
                self.assertEqual(memory.db.execute("SELECT state FROM operations").fetchall(), [("DONE",)])
            finally:
                memory.close()

    def test_expected_config_change_is_provenance_only(self):
        revision = "1" * 40
        base = {"RootFS": {"Layers": ["old"]}, "Config": {
            "Env": ["HARUN_SOURCE_COMMIT=" + publisher.BASE_REV, "FIXTURE=YES"],
            "Labels": {**publisher.LABELS, publisher.LOCK: publisher.BASE_REV},
            "User": "10002:10002"}}
        candidate = {"RootFS": {"Layers": ["old", "added"]}, "Config": {
            "Env": ["HARUN_SOURCE_COMMIT=" + revision, "FIXTURE=YES"],
            "Labels": {**publisher.LABELS, publisher.LOCK: revision},
            "User": "10002:10002"}}
        publisher.inherited(base, candidate, revision)
        candidate["Config"]["Env"][-1] = "FIXTURE=NO"
        with self.assertRaisesRegex(RuntimeError, "CANDIDATE_RUNTIME_CONFIG_MISMATCH"):
            publisher.inherited(base, candidate, revision)
        candidate["Config"]["Env"][-1] = "FIXTURE=YES"
        candidate["Config"]["Labels"][publisher.LOCK] = publisher.BASE_REV
        with self.assertRaisesRegex(RuntimeError, "CANDIDATE_LABELS_MISMATCH"):
            publisher.inherited(base, candidate, revision)

    def test_invalid_parent_fails_before_build_smoke_and_push(self):
        p = publisher.LOGIN_MINI
        # The previous publication workflow expected the pre-Terra contract.
        # A valid image and revision with that obsolete label must be refused.
        record = {"Id": p.parent_id, "RepoDigests": [p.base]}
        with patch.dict(publisher.os.environ, {"GITHUB_SHA": "1" * 40}), \
                patch.object(publisher, "inspect", return_value={**record, "Config": {
                    "Labels": {**publisher.LABELS, publisher.LOCK: p.parent_revision}},
                    "Os": "linux", "Architecture": "amd64"}), \
                patch.object(publisher, "registry_config", return_value="sha256:"+"1"*64), \
                patch.object(publisher, "docker") as docker:
            with self.assertRaisesRegex(RuntimeError, "STAGED_PARENT_IDENTITY_MISMATCH"):
                publisher.publish(publisher.login_mini_inputs(), publisher.LOGIN_MINI)
            docker.assert_called_once_with("pull", "--platform", "linux/amd64", publisher.LOGIN_MINI.base)

    def test_publish_workflow_preserves_owner_main_scope(self):
        text = (Path(__file__).resolve().parents[1] /
                ".github/workflows/top50-hold-206-mini-image.yml").read_text()
        for needle in ("github.event_name == 'workflow_dispatch'", "github.repository_id == '1404087844'",
                       "github.actor_id == '325709525'", "github.triggering_actor == 'harun5231'",
                       "github.ref == 'refs/heads/main'", "needs: check-top50-hold-206"):
            self.assertIn(needle, text)
        for module in ("test_dashboard_login", "test_native_login_notice", "test_neurobro_owner_notice",
                       "test_mini_open_analysis", "test_sent_analysis_chain"):
            self.assertIn("tests." + module, text)
        self.assertIn("tests.test_terra_entrysl", text)
        self.assertIn("tests.test_terra_quota_recovery", text)
        self.assertEqual(text.count("packages: write"), 1)
        self.assertIn("default: login-mini", text)
        self.assertIn("--login-mini --publish", text)
        self.assertNotIn("--terra --publish", text)
        self.assertNotIn(" --discussion-structure --publish", text)
        self.assertNotIn("publish_top50_hold_206_mini.py --publish", text)
        self.assertNotIn("pull_request_target", text)
        self.assertNotIn("self-hosted", text)
