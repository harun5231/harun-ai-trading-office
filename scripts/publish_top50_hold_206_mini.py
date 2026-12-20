"""Package a pinned Mini overlay without deploying or contacting a model."""
import ast
import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zlib

if __package__:
    from . import prepare_mini_dialogue_runtime as runtime
else:
    import prepare_mini_dialogue_runtime as runtime

SMOKE_SHA = "ed33b9c5dd871aeb03e9a9e81040710e88c473287e770451a7efd28733573c09"

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = "ghcr.io/harun5231/harun-neurobro-agent"
BASE_ID = "sha256:c9eb3956b0f6927ef59711b1669d180af86fa8aca806e3f09883d719768c9f39"
BASE = REGISTRY + "@" + BASE_ID
BASE_REV = "7d0c720827d1da63a734bedf76e6d88eafb91392"
OFFICE_FIX = "7d6cf5aecb34f4296f2260a6f2340ae321b355c9"
ORIGINAL_STAGE_ID = "sha256:cfc70f11552446a841929fc336359c6a6290b57ab09fb7c5eeeda1b29b659122"
SOURCE = "https://github.com/harun5231/harun-ai-trading-office"
CONTRACT = "e761f33a1575ff404535d71dc512d959eb80aca17b34a028b78640ee74d114fd"
TERRA_CONTRACT = "34cb134a5f2785b01e7ce9ba48714c899c5f4547dcf7f96748fa802d3c0deaf9"
LOGIN_MINI_CONTRACT = "5b357b14933e0a829058525e620f6cefcc6cde9bbaa0c9a754a976be7c9c8e21"
CONTRACT_PATH = "contracts/neurobro-dialogue.contract.json"
BRIDGE = "agent/native_status_bridge.py"
BRIDGE_BEFORE = "f6ad632038414188572d5de9a53c5d71ac2cd6d5cf7f08c559e6300787bede9c"
LLM = "agent/llm.py"
PAYLOAD = "edb6f8db01763a68190dbc30278841af52fbdebcc974d41ef2995391526d7355"
BEFORE = {
    "agent/dialogue_service.py": "f90a3fe4ca6d22f8776794dbcf29a4d0ec8a93b601c2b12f5e0eb2d858c1af14",
    "agent/llm.py": "f74911e9999c1f918f4651a5ae0555004a7401ab64ec1c67d40201ad2328110a",
    "agent/native_prompt_composition.py": "4d2ed0100690aaf8ccd3fe3324ec3e8f80d499f6bfa1b516c56c155ab501ce02",
}
AFTER = {
    **BEFORE,
    "agent/dialogue_service.py": "d18b347364f9803f9476549633b9c7635b885041db36c82bd9c0a6aef77f7711",
    "agent/llm.py": "730e242b878c14c86582449af72f36cee315ba31a256650fd88292f855f6e33b",
}
OVERLAY = {"agent/dialogue_service.py", "agent/llm.py"}
LABELS = {
    "org.opencontainers.image.source": SOURCE,
    "io.harun.agent.contract.sha256": CONTRACT,
}
LOCK = "org.opencontainers.image.revision"
SERVICE = "agent/dialogue_service.py"
STRUCTURE_HELPER = "_without_discussion_structure"
STRUCTURE_BEFORE = "1fa1fa4840c6f0ffc04834ae55584a6da5d5e7de02697834bcc3f2bc026d6c42"
STRUCTURE_AFTER = "5c4260769eec1ddf6d4060281276f7e0b0ff17f724178eb6106929143f3df770"
STRUCTURE_SERVICE = "2404e57a74474bab55fec3c0abeb2d33fc7f530f8ac8e59acc93bde476af4869"
CLARIFICATION_SERVICE = "97673aa1c2862c994005388b3f19c519be85e266af0f6af8754ac065a8daca4d"


@dataclass(frozen=True)
class Publication:
    name: str
    tag: str
    parent_id: str
    parent_revision: str
    before: dict
    after: dict
    evidence: dict
    contract: str = CONTRACT

    @property
    def base(self):
        return REGISTRY + "@" + self.parent_id


HOLD_206 = Publication(
    "TOP50_HOLD_206_STAGED_RUNTIME", "dialogue-top50-hold206", BASE_ID, BASE_REV,
    BEFORE, AFTER, dict(office_fix_commit=OFFICE_FIX, staged_mini_image_id=ORIGINAL_STAGE_ID,
                        stage_ops_run=47983094797, stage_attestation_ops_run=47995064126),
)
DISCUSSION_STRUCTURE = Publication(
    "TOP50_MINI_DISCUSSION_STRUCTURE_V1", "dialogue-top50-structure",
    "sha256:605b49aae9ef848bc3c2acd3f810cae12f191975619539787483e908c2a0e2c4",
    "6793ef219ddc628868a0944c3fd0aed3fbd94c81", AFTER,
    {**AFTER, SERVICE: CLARIFICATION_SERVICE},
    dict(office_fix_commit="4c85655d284c6ce49a1a68c2ac0bbfb71b37cbfb",
         replaced_source=SERVICE, replaced_source_sha256=AFTER[SERVICE]),
)
# Keep the exact published V1 preimage independent of future source pins.
TERRA_V1 = Publication(
    "TOP50_DIALOGUE_TERRA_V1", "dialogue-top50-terra",
    "sha256:36257872f68b81d92d4af116f5b4b266fbc413e5469a10f1053fd4465dc0f9d3",
    "06273d79cf03c93a82d49ee95d151a23a4eec9ef",
    {**DISCUSSION_STRUCTURE.after, BRIDGE: BRIDGE_BEFORE, CONTRACT_PATH: CONTRACT},
    {**DISCUSSION_STRUCTURE.after, SERVICE: "84296959e85bbc8ba100966f481dd2f64f8f06ef052bf879f14319f37953f93e",
     LLM: "4a69a71697ffe61dbe3dfa182861078f873817296cc50cf5045b26e152b4c78b",
     BRIDGE: "4d4fccf23fede2d0b5f6bc8f42fb20056eb87ca7858e32c078af5a85f84e94b0", CONTRACT_PATH: TERRA_CONTRACT},
    dict(model="gpt-6.1-terra", parent_activation_run=48588360150),
    contract=TERRA_CONTRACT,
)
# Published by 48983664689, installed by 48983842784. Only the analysis
# instructions and the service's exact client hash change in this layer.
TERRA_V2 = Publication(
    "TOP50_DIALOGUE_TERRA_V2", "dialogue-top50-terra",
    "sha256:1dc6fadc31605869c5806870e8547f368a92929ff6740a22da0f93506a10735d",
    "8e613bd5a7605375f87b58bcd49cd811bf838f33",
    TERRA_V1.after, {**TERRA_V1.after,
                     SERVICE: "be0bbae617ec14d74cf0347bcaf3a442e4f9c97ab4bec797bd119a0ef84c0357",
                     LLM: "4d30ee325b897f8613e0f9e9dfd34d29742e0f03501fb24eb05a0b89f238e9e6"},
    dict(model="gpt-6.1-terra", parent_activation_run=48983842784),
    contract=TERRA_CONTRACT,
)
# The deployed parent is the Terra HOLD release from publication 49052440203.
TERRA_V3 = Publication(
    "TOP50_DIALOGUE_TERRA_V3", "dialogue-top50-terra",
    "sha256:32fc527258c2cb5e178e1763af8dd4bab0ad6ab11763b86dd48b177e18976d82",
    "e8ea3b84eda7c76c6fcfda2d88b29ad8e4fc3657",
    TERRA_V2.after, {**TERRA_V2.after, SERVICE: runtime.TERRA_V3_SERVICE_SHA256,
                     LLM: runtime.TERRA_V3_MODEL_SHA256},
    dict(model="gpt-6.1-terra", parent_activation_run=49052658714),
    contract=TERRA_CONTRACT,
)
# Overlay only the two reviewed quota-recovery sources on the active TP image.
TERRA_V4 = Publication(
    "TOP50_DIALOGUE_TERRA_V4", "dialogue-top50-terra",
    "sha256:d7d00355315b12ef441671f83634c62c06e61891d897450a21cac8145622078d",
    "6868f2aefb3d0278016bcd81b74f75452e3999bf",
    TERRA_V3.after, {**TERRA_V3.after, SERVICE: runtime.TERRA_V4_SERVICE_SHA256,
                     LLM: runtime.TERRA_V4_MODEL_SHA256},
    dict(model="gpt-6.1-terra", parent_activation_run=49057728323),
    contract=TERRA_CONTRACT,
)

# Keep the live quota recovery, provider contract, composer and status bridge.
TERRA_V5 = Publication(
    "TOP50_DIALOGUE_TERRA_V5", "dialogue-top50-terra",
    "sha256:0c84dfc84c4a84198867b73e367b7ca4bfe7155ed83be19e0552a2b5ffc5509f",
    "31fd33ad07b9c41fbbd7c7ee9b641cec5080e741",
    TERRA_V4.after, {**TERRA_V4.after, SERVICE: runtime.TERRA_V5_SERVICE_SHA256,
                     LLM: runtime.TERRA_V5_MODEL_SHA256},
    dict(model="gpt-6.1-terra", parent_activation_run=49215230816),
    contract=TERRA_CONTRACT,
)


# One-character bases and an optional advisory TP. Keep the verified V5
# composer and provider contract, including all quota and recovery guards.
TERRA_V6 = Publication(
    "TOP50_DIALOGUE_TERRA_V6", "dialogue-top50-terra",
    "sha256:e4e87f77094f0ca5e82d042aa6defa54282728d6703be413c833f2d81bee8192",
    "25f23441416c288016e813e82ec62f3d9deccc9f",
    TERRA_V5.after, {**TERRA_V5.after, SERVICE: runtime.TERRA_V6_SERVICE_SHA256,
                     LLM: runtime.TERRA_V6_MODEL_SHA256},
    dict(model="gpt-6.1-terra", parent_activation_run=49438206745),
    contract=TERRA_CONTRACT,
)


# V7 was published without activation. Bind the chart-only client to the
# observed V6 release, preserving the provider, composer and bridge bytes.
TERRA_V8 = Publication(
    "TOP50_DIALOGUE_TERRA_V8", "dialogue-top50-terra",
    "sha256:07e04fdafe2958cb3b9bb08c7c8997355110b1dd6daf674049b3dcaa674b80d7",
    "74028922b7e1462573b792061d6153df960e2f9c",
    TERRA_V6.after, {**TERRA_V6.after, SERVICE: runtime.TERRA_V8_SERVICE_SHA256, LLM: runtime.TERRA_V8_MODEL_SHA256},
    dict(model="gpt-6.1-terra", parent_activation_run=49456946651),
    contract=TERRA_CONTRACT,
)


# Keep the active V8 chart-only base, including provider and native composer.
TERRA = Publication(
    "TOP50_DIALOGUE_TERRA_V9", "dialogue-top50-terra",
    "sha256:f3eb2c61953de0ff1609be69662ef27a53f75d3a4ead3be18849091d380fa6b4",
    "0b4a395e9e61049fcfc9a01bd009d3cad72fdd4d",
    TERRA_V8.after, {**TERRA_V8.after, SERVICE: "74c3f4772de372299a71c0671a2f652e0cc02c7891fdd88b165f017d0e813a3e",
                     LLM: "f9e20c5daf4ce83632eefd358b8acc8c31c0892aaa6b4413b8da5d1a4ad5a2bf"},
    dict(model="gpt-6.1-terra", parent_activation_run=49518123255),
    contract=TERRA_CONTRACT,
)


# V9 was published but never activated. Derive only from the live two-chart
# image. Retain all historical profiles for provenance, not publication.
LOGIN_MINI = Publication(
    "TOP50_DIALOGUE_LOGIN_MINI", "dialogue-top50-login-mini",
    TERRA.parent_id, TERRA.parent_revision, TERRA_V8.after,
    {**TERRA_V8.after, SERVICE: runtime.SOURCE_SHA256, LLM: runtime.MODEL_SOURCE_SHA256,
     BRIDGE: runtime.UNCHANGED_SOURCES[BRIDGE], CONTRACT_PATH: LOGIN_MINI_CONTRACT},
    dict(model="gpt-5.4-mini", parent_activation_run=49518123255),
    contract=LOGIN_MINI_CONTRACT,
)


def need(condition, error):
    if not condition:
        raise RuntimeError(error)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def inputs():
    packed = (ROOT / "deploy/top50-hold-206-runtime.json").read_bytes()
    need(digest(packed) == PAYLOAD, "STAGED_PAYLOAD_MISMATCH")
    # Retain the old profile's exact contract by undoing the two approved changes.
    contract = (ROOT / "deploy/neurobro-dialogue.contract.json").read_bytes()
    chart = contract.replace(b"gpt-5.4-mini", b"gpt-6.1-terra").replace(b"GPT_5_4_MINI", b"GPT_6_1_TERRA")
    retained = chart.replace(b"gpt-6.1-terra", b"gpt-5-mini").replace(b"GPT_6_1_TERRA", b"GPT_5_MINI")
    need(digest(contract) == LOGIN_MINI_CONTRACT and digest(chart) == TERRA_CONTRACT
         and digest(retained) == CONTRACT,
         "STAGED_PROVIDER_CONTRACT_MISMATCH")
    need(digest((ROOT / "scripts/smoke_top50_hold_206_mini.py").read_bytes()) == SMOKE_SHA,
         "OFFLINE_SMOKE_FIXTURE_MISMATCH")
    data = json.loads(packed)
    need(set(data) == OVERLAY, "STAGED_PAYLOAD_SCOPE")
    result = {}
    for path, encoded in data.items():
        raw = zlib.decompress(base64.b85decode(encoded))
        need(len(raw) <= 262144 and digest(raw) == AFTER[path], "STAGED_RUNTIME_BYTES_MISMATCH")
        compile(raw, path, "exec")
        result[path] = raw
    return result


def structure_helper(source):
    matches = [node for node in ast.parse(source).body
               if isinstance(node, ast.FunctionDef) and node.name == STRUCTURE_HELPER]
    need(len(matches) == 1, "DISCUSSION_STRUCTURE_HELPER_UNVERIFIED")
    return ast.get_source_segment(source, matches[0])


def discussion_structure_inputs():
    """Prepare the reviewed discussion guards on the installed #206 source."""
    retained = inputs()[SERVICE].decode()
    reviewed_source = (ROOT / SERVICE).read_text()
    old = structure_helper(retained)
    reviewed = structure_helper(reviewed_source)
    need(retained.count(old) == 1 and digest(old.encode()) == STRUCTURE_BEFORE
         and digest(reviewed.encode()) == STRUCTURE_AFTER,
         "DISCUSSION_STRUCTURE_PREIMAGE_CHANGED")
    candidate = runtime.apply_reviewed_analysis_guards(retained, reviewed_source).encode()
    need(digest(candidate) == CLARIFICATION_SERVICE, "DISCUSSION_STRUCTURE_POSTIMAGE_CHANGED")
    compile(candidate, SERVICE, "exec")
    return {SERVICE: candidate}


def login_mini_inputs():
    discussion_structure_inputs()
    result = {SERVICE: runtime.build_source(), LLM: (ROOT / LLM).read_bytes(),
              BRIDGE: (ROOT / BRIDGE).read_bytes(),
              CONTRACT_PATH: (ROOT / "deploy/neurobro-dialogue.contract.json").read_bytes()}
    p = LOGIN_MINI
    need(set(result) == {name for name in p.before if p.before[name] != p.after[name]},
         "LOGIN_MINI_OVERLAY_SCOPE_CHANGED")
    for path, raw in result.items():
        need(digest(raw) == p.after[path], "LOGIN_MINI_BYTES_UNVERIFIED")
        if path == CONTRACT_PATH:
            need(json.loads(raw)["model"] == p.evidence["model"], "LOGIN_MINI_MODEL_CHANGED")
        else:
            compile(raw, path, "exec")
    need(result[SERVICE].count(p.after[LLM].encode()) == 1 and p.before[LLM].encode() not in result[SERVICE]
         and digest(runtime.build_terra_v8_source()) == p.before[SERVICE], "LOGIN_MINI_SERVICE_PIN_MISMATCH")
    return result


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], check=True, text=True, timeout=240, **kwargs)


def inspect(image):
    [record] = json.loads(docker("image", "inspect", image, capture_output=True).stdout)
    return record


def registry_config(reference, depth=0):
    """Independently bind manifest/index bytes to the config digest."""
    need(re.fullmatch(re.escape(REGISTRY) + r"@sha256:[0-9a-f]{64}",reference)
         and depth <= 1, "REGISTRY_DESCRIPTOR_SCOPE")
    raw = docker("buildx","imagetools","inspect","--raw",reference,capture_output=True).stdout.encode()
    expected = reference.rsplit(":",1)[1]
    if raw.endswith(b"\n") and digest(raw) != expected:
        raw = raw[:-1]
    need(0 < len(raw) <= 65536 and digest(raw) == expected, "REGISTRY_DESCRIPTOR_DIGEST_MISMATCH")
    data = json.loads(raw)
    need(data.get("schemaVersion") == 2, "REGISTRY_DESCRIPTOR_SCHEMA_MISMATCH")
    if "manifests" in data:
        rows = [entry for entry in data["manifests"] if entry.get("platform",{}).get("os") == "linux"
                and entry.get("platform",{}).get("architecture") == "amd64"]
        need(len(rows) == 1, "REGISTRY_PLATFORM_AMBIGUOUS")
        return registry_config(REGISTRY+"@"+rows[0]["digest"],depth+1)
    identity = data.get("config",{}).get("digest")
    need(isinstance(identity,str) and re.fullmatch(r"sha256:[0-9a-f]{64}",identity),
         "REGISTRY_CONFIG_DIGEST_UNVERIFIED")
    return identity


ISOLATION = ("--rm", "--network", "none", "--read-only", "--user", "10002:10002",
             "--group-add", "10001", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
             "--pids-limit", "64", "--memory", "256m", "--cpus", "0.5")


def hashes(image, expected):
    code = ("import json,hashlib; from pathlib import Path; print(json.dumps("
            "{p:hashlib.sha256((Path('/app')/p).read_bytes()).hexdigest() for p in "
            + repr(sorted(expected)) + "}))")
    out = docker("run", *ISOLATION, "--entrypoint", "python", image, "-I", "-B", "-S", "-c", code,
                 capture_output=True)
    need(json.loads(out.stdout) == expected, "CONTAINER_BYTES_MISMATCH")


def inherited(parent, candidate, revision, publication=HOLD_206):
    old = parent["RootFS"]["Layers"]
    new = candidate["RootFS"]["Layers"]
    need(new[:-1] == old and len(new) == len(old) + 1, "PARENT_LAYERS_MISMATCH")
    old_config = {k: v for k, v in parent["Config"].items() if k != "Image"}
    new_config = {k: v for k, v in candidate["Config"].items() if k != "Image"}
    need(old_config.pop("Labels").get(LOCK) == publication.parent_revision, "PARENT_REVISION_MISMATCH")
    labels = new_config.pop("Labels")
    need(labels == {**parent["Config"]["Labels"], **LABELS, LOCK: revision,
                    "io.harun.agent.contract.sha256": publication.contract},
         "CANDIDATE_LABELS_MISMATCH")
    marker = "HARUN_SOURCE_COMMIT="
    old_env = old_config.pop("Env")
    new_env = new_config.pop("Env")
    need([v for v in old_env if v.startswith(marker)] == [marker + publication.parent_revision],
         "PARENT_ENV_REVISION_MISMATCH")
    need([v for v in new_env if v.startswith(marker)] == [marker + revision], "CANDIDATE_ENV_REVISION_MISMATCH")
    need([v for v in old_env if not v.startswith(marker)] ==
         [v for v in new_env if not v.startswith(marker)] and old_config == new_config,
         "CANDIDATE_RUNTIME_CONFIG_MISMATCH")


def smoke_fixture(publication):
    # Adapt only the checked digests and the three model assertions in the
    # immutable #206 fixture. No fallback model is accepted in the new image.
    fixture = (ROOT / "scripts/smoke_top50_hold_206_mini.py").read_text()
    need(digest(fixture.encode()) == SMOKE_SHA, "OFFLINE_SMOKE_FIXTURE_MISMATCH")
    standard = {
        STRUCTURE_SERVICE: publication.after[SERVICE],
        AFTER[LLM]: publication.after[LLM],
        "419ce2902b2c10bece30182a4347ce749e2f386bcd13f273de110baa603186aa":
            publication.after["agent/native_prompt_composition.py"],
    }
    for old, new in standard.items():
        need(fixture.count(old) == 1, "OFFLINE_SMOKE_HASH_PROFILE_MISMATCH")
        fixture = fixture.replace(old, new)
    if publication in (TERRA_V1, TERRA_V2, TERRA_V3, TERRA_V4, TERRA_V5, TERRA_V6, TERRA_V8, TERRA, LOGIN_MINI):
        need(fixture.count("gpt-5-mini") == 3, "OFFLINE_SMOKE_MODEL_PROFILE_MISMATCH")
        fixture = fixture.replace("gpt-5-mini", publication.evidence["model"])
    return fixture


def publish(overlays, publication=HOLD_206):
    need(publication is LOGIN_MINI and overlays == login_mini_inputs(), "LOGIN_MINI_PUBLICATION_REQUIRED")
    revision = os.environ["GITHUB_SHA"]
    need(re.fullmatch("[0-9a-f]{40}", revision) is not None and revision != OFFICE_FIX,
         "PACKAGING_REVISION_MISMATCH")
    image = REGISTRY + ":" + publication.tag + "-" + revision
    base = publication.base
    docker("pull", "--platform", "linux/amd64", base)
    parent = inspect(base)
    parent_config = registry_config(base)
    labels = parent["Config"].get("Labels") or {}
    parent_contract = publication.before.get(CONTRACT_PATH, CONTRACT)
    print(json.dumps(dict(checked_parent_ref=base, hosted_parent_image_id=parent["Id"],
                         parent_registry_config_digest=parent_config, repo_digest_matched=base in parent["RepoDigests"],
                         source_label_matched=labels.get("org.opencontainers.image.source")==SOURCE,
                         contract_label_matched=labels.get("io.harun.agent.contract.sha256")==parent_contract,
                         revision_label_matched=labels.get(LOCK)==publication.parent_revision,
                         platform=[parent["Os"], parent["Architecture"]]), sort_keys=True))
    # #2135 independently shows the staged parent bound to BASE on the VPS.
    # Host engines may surface the manifest or the image config as the local ID.
    need(parent["Id"] in (publication.parent_id,parent_config) and base in parent["RepoDigests"]
         and (parent["Os"], parent["Architecture"]) == ("linux", "amd64")
         and not parent["Config"].get("OnBuild")
         and labels.get(LOCK) == publication.parent_revision
         and labels.get("org.opencontainers.image.source") == SOURCE
         and labels.get("io.harun.agent.contract.sha256") == parent_contract,
         "STAGED_PARENT_IDENTITY_MISMATCH")
    hashes(base, publication.before)
    with tempfile.TemporaryDirectory(prefix="top50-hold-206-") as tmp:
        tmp = Path(tmp)
        for path, raw in overlays.items():
            dest = tmp / "app" / path
            dest.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            for directory in (tmp / "app", dest.parent):
                directory.chmod(0o755)
            dest.write_bytes(raw)
            dest.chmod(0o444)
        # The only config changes are provenance.
        (tmp / "Dockerfile").write_text(
            f"FROM {base}\nCOPY --chown=10001:10001 app/ /app/\n"
            f'LABEL {LOCK}="{revision}"\n'
            f'LABEL io.harun.agent.contract.sha256="{publication.contract}"\n'
            f'ENV HARUN_SOURCE_COMMIT="{revision}"\n')
        docker("build", "--platform", "linux/amd64", "--network", "none", "--pull=false",
               "--tag", image, str(tmp))
    record = inspect(image)
    image_id = record["Id"]
    need(re.fullmatch(r"sha256:[0-9a-f]{64}", image_id)
         and image_id not in (publication.parent_id, ORIGINAL_STAGE_ID)
         and (record["Os"], record["Architecture"]) == ("linux", "amd64")
         and type(record["Size"]) is int and 0 < record["Size"] <= 1024**3,
         "CANDIDATE_IDENTITY_MISMATCH")
    inherited(parent, record, revision, publication)
    hashes(image, publication.after)
    fixture = smoke_fixture(publication)
    with tempfile.TemporaryDirectory(prefix="top50-hold-smoke-") as tmp:
        path = Path(tmp) / "smoke.py"
        path.write_text(fixture)
        docker("run", *ISOLATION,
               "--tmpfs", "/tmp:rw,nosuid,nodev,size=32m,uid=10002,gid=10002,mode=0700",
               "--tmpfs", "/data:rw,nosuid,nodev,size=32m,uid=10002,gid=10002,mode=0700",
               "--mount", f"type=bind,src={path},dst=/smoke.py,readonly",
               "--entrypoint", "python", image, "/smoke.py")
    docker("push", image)
    repo_digests = [ref for ref in inspect(image).get("RepoDigests", [])
                    if re.fullmatch(re.escape(REGISTRY) + r"@sha256:[0-9a-f]{64}", ref)]
    need(len(repo_digests) == 1, "PUBLISHED_MINI_DIGEST_UNVERIFIED")
    [reference] = repo_digests
    docker("pull", "--platform", "linux/amd64", reference)
    registry_config_id = registry_config(reference)
    round_trip = inspect(reference)
    manifest_id = reference.rsplit("@",1)[1]
    need({image_id,round_trip["Id"]} <= {registry_config_id,manifest_id}
         and round_trip["RootFS"] == record["RootFS"]
         and round_trip["Config"] == record["Config"], "PUBLISH_ROUND_TRIP_ID_MISMATCH")
    hashes(reference, publication.after)
    report = dict(schema_version=1, publication_profile=publication.name,
                  source_repository="harun5231/harun-ai-trading-office", source_commit=revision,
                  image=reference, image_id=round_trip["Id"],
                  registry_config_digest=registry_config_id, hosted_build_id=image_id,
                  provider_contract_sha256=publication.contract, mode="NATIVE_DELEGATED_DIALOGUE",
                  uid=10002, native_caller_uid=10001, base_image=base, source_files=publication.after,
                  missing_key_smoke_verified=True, deployment_authorized=False, **publication.evidence)
    evidence = json.dumps(report, sort_keys=True) + "\n"
    Path("top50-hold-206-mini-image.json").write_text(evidence)
    print(evidence)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write("\n```json\n" + evidence + "```\n")


if __name__ == "__main__":
    args = sys.argv[1:]
    profile = args[0] if args and args[0] in ("--discussion-structure", "--login-mini") else None
    if profile:
        args = args[1:]
    need(args in (["--check"], ["--publish"]), "EXPLICIT_PROFILE_MODE_REQUIRED")
    publication, build = {None: (HOLD_206, inputs), "--discussion-structure": (DISCUSSION_STRUCTURE, discussion_structure_inputs),
                          "--login-mini": (LOGIN_MINI, login_mini_inputs)}[profile]
    need(args == ["--check"] or publication is LOGIN_MINI, "LOGIN_MINI_PUBLICATION_REQUIRED")
    overlays = build()
    compile(smoke_fixture(publication), "offline-smoke.py", "exec")
    if args == ["--publish"]:
        publish(overlays, publication)
    else:
        print(f"Verified exact Mini overlay for {publication.name}")
