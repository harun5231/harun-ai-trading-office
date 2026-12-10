"""Release safeguards for the fixed #2132 runtime, no registry or provider access."""
import json
import types
import unittest
from unittest.mock import patch
from pathlib import Path

from scripts import publish_top50_hold_206_mini as publisher

class PublicationScopeTests(unittest.TestCase):
    def test_exact_stage_overlays(self):
        files = publisher.inputs()
        self.assertEqual(set(files), set(publisher.AFTER) - {"agent/native_prompt_composition.py"})
        self.assertEqual({path: publisher.digest(data) for path,data in files.items()},
                         {path: publisher.AFTER[path] for path in files})

    def test_structure_successor_changes_only_reviewed_helper(self):
        [candidate_path] = publisher.discussion_structure_inputs()
        self.assertEqual(candidate_path, publisher.SERVICE)
        active = publisher.inputs()[candidate_path].decode()
        candidate = publisher.discussion_structure_inputs()[candidate_path].decode()
        previous_helper = publisher.structure_helper(active)
        successor_helper = publisher.structure_helper(candidate)
        self.assertEqual(candidate.replace(successor_helper, previous_helper, 1), active)
        publication = publisher.DISCUSSION_STRUCTURE
        self.assertEqual(publication.before, publisher.AFTER)
        self.assertEqual(publication.after, {**publication.before,
                         candidate_path: publisher.digest(candidate.encode())})

    def test_installed_mini_rejects_previously_proven_grammar_and_successor_keeps_price_guard(self):
        service_path = publisher.SERVICE
        modules = []
        for source in (publisher.inputs()[service_path], publisher.discussion_structure_inputs()[service_path]):
            module = types.ModuleType("agent.dialogue_service_offline_fixture")
            module.__package__ = "agent"
            exec(compile(source, service_path, "exec"), vars(module))
            modules.append(module)
        before, after = modules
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
        record = {"Id": "sha256:" + "0" * 64, "RepoDigests": [publisher.BASE]}
        with patch.dict(publisher.os.environ, {"GITHUB_SHA": "1" * 40}), \
                patch.object(publisher, "inspect", return_value={**record, "Config": {"Labels": {}},
                    "Os": "linux", "Architecture": "amd64"}), \
                patch.object(publisher, "registry_config", return_value="sha256:"+"1"*64), \
                patch.object(publisher, "docker") as docker:
            with self.assertRaisesRegex(RuntimeError, "STAGED_PARENT_IDENTITY_MISMATCH"):
                publisher.publish(publisher.inputs())
            docker.assert_called_once_with("pull", "--platform", "linux/amd64", publisher.BASE)

    def test_publish_workflow_preserves_owner_main_scope(self):
        text = (Path(__file__).resolve().parents[1] /
                ".github/workflows/top50-hold-206-mini-image.yml").read_text()
        for needle in ("github.event_name == 'workflow_dispatch'", "github.repository_id == '1404087844'",
                       "github.actor_id == '325709525'", "github.triggering_actor == 'harun5231'",
                       "github.ref == 'refs/heads/main'", "needs: check-top50-hold-206"):
            self.assertIn(needle, text)
        self.assertEqual(text.count("packages: write"), 1)
        self.assertNotIn("pull_request_target", text)
        self.assertNotIn("self-hosted", text)
