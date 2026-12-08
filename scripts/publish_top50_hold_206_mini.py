"""Package only the reviewed #2132 Mini overlay. Never deploy or contact a model."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zlib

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


def need(condition, error):
    if not condition:
        raise RuntimeError(error)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def inputs():
    packed = (ROOT / "deploy/top50-hold-206-runtime.json").read_bytes()
    need(digest(packed) == PAYLOAD, "STAGED_PAYLOAD_MISMATCH")
    need(digest((ROOT / "deploy/neurobro-dialogue.contract.json").read_bytes()) == CONTRACT,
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


def inherited(parent, candidate, revision):
    old = parent["RootFS"]["Layers"]
    new = candidate["RootFS"]["Layers"]
    need(new[:-1] == old and len(new) == len(old) + 1, "PARENT_LAYERS_MISMATCH")
    old_config = {k: v for k, v in parent["Config"].items() if k != "Image"}
    new_config = {k: v for k, v in candidate["Config"].items() if k != "Image"}
    need(old_config.pop("Labels").get(LOCK) == BASE_REV, "PARENT_REVISION_MISMATCH")
    labels = new_config.pop("Labels")
    need(labels == {**parent["Config"]["Labels"], **LABELS, LOCK: revision},
         "CANDIDATE_LABELS_MISMATCH")
    marker = "HARUN_SOURCE_COMMIT="
    old_env = old_config.pop("Env")
    new_env = new_config.pop("Env")
    need([v for v in old_env if v.startswith(marker)] == [marker + BASE_REV], "PARENT_ENV_REVISION_MISMATCH")
    need([v for v in new_env if v.startswith(marker)] == [marker + revision], "CANDIDATE_ENV_REVISION_MISMATCH")
    need([v for v in old_env if not v.startswith(marker)] ==
         [v for v in new_env if not v.startswith(marker)] and old_config == new_config,
         "CANDIDATE_RUNTIME_CONFIG_MISMATCH")


def publish(overlays):
    revision = os.environ["GITHUB_SHA"]
    need(re.fullmatch("[0-9a-f]{40}", revision) is not None and revision != OFFICE_FIX,
         "PACKAGING_REVISION_MISMATCH")
    image = REGISTRY + ":dialogue-top50-hold206-" + revision
    docker("pull", "--platform", "linux/amd64", BASE)
    parent = inspect(BASE)
    parent_config = registry_config(BASE)
    labels = parent["Config"].get("Labels") or {}
    print(json.dumps(dict(checked_parent_ref=BASE, hosted_parent_image_id=parent["Id"],
                         parent_registry_config_digest=parent_config, repo_digest_matched=BASE in parent["RepoDigests"],
                         source_label_matched=labels.get("org.opencontainers.image.source")==SOURCE,
                         contract_label_matched=labels.get("io.harun.agent.contract.sha256")==CONTRACT,
                         revision_label_matched=labels.get(LOCK)==BASE_REV,
                         platform=[parent["Os"], parent["Architecture"]]), sort_keys=True))
    # #2135 independently shows the staged parent bound to BASE on the VPS.
    # Host engines may surface the manifest or the image config as the local ID.
    need(parent["Id"] in (BASE_ID,parent_config) and BASE in parent["RepoDigests"]
         and (parent["Os"], parent["Architecture"]) == ("linux", "amd64")
         and not parent["Config"].get("OnBuild")
         and all(parent["Config"]["Labels"].get(k) == v for k, v in LABELS.items()),
         "STAGED_PARENT_IDENTITY_MISMATCH")
    hashes(BASE, BEFORE)
    with tempfile.TemporaryDirectory(prefix="top50-hold-206-") as tmp:
        tmp = Path(tmp)
        for path, raw in overlays.items():
            dest = tmp / "app" / path
            dest.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            for directory in (tmp / "app", dest.parent):
                directory.chmod(0o755)
            dest.write_bytes(raw)
            dest.chmod(0o444)
        # Byte-for-byte overlay from #2132. The only config changes are provenance.
        (tmp / "Dockerfile").write_text(
            f"FROM {BASE}\nCOPY --chown=10001:10001 app/ /app/\n"
            f'LABEL {LOCK}="{revision}"\n'
            f'ENV HARUN_SOURCE_COMMIT="{revision}"\n')
        docker("build", "--platform", "linux/amd64", "--network", "none", "--pull=false",
               "--tag", image, str(tmp))
    record = inspect(image)
    image_id = record["Id"]
    need(re.fullmatch(r"sha256:[0-9a-f]{64}", image_id)
         and image_id not in (BASE_ID, ORIGINAL_STAGE_ID)
         and (record["Os"], record["Architecture"]) == ("linux", "amd64")
         and type(record["Size"]) is int and 0 < record["Size"] <= 1024**3,
         "CANDIDATE_IDENTITY_MISMATCH")
    inherited(parent, record, revision)
    hashes(image, AFTER)
    # Existing operational smoke with a stricter, single fixed hash profile for this candidate.
    standard = {
        "2404e57a74474bab55fec3c0abeb2d33fc7f530f8ac8e59acc93bde476af4869":
            AFTER["agent/dialogue_service.py"],
        "419ce2902b2c10bece30182a4347ce749e2f386bcd13f273de110baa603186aa":
            AFTER["agent/native_prompt_composition.py"],
    }
    # Use the PR #206 smoke fixture pinned separately, not main's legacy smoke.
    fixture = (ROOT / "scripts/smoke_top50_hold_206_mini.py").read_text()
    need(digest(fixture.encode()) == SMOKE_SHA, "OFFLINE_SMOKE_FIXTURE_MISMATCH")
    for old, new in standard.items():
        need(fixture.count(old) == 1, "OFFLINE_SMOKE_HASH_PROFILE_MISMATCH")
        fixture = fixture.replace(old, new)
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
    hashes(reference, AFTER)
    report = dict(schema_version=1, publication_profile="TOP50_HOLD_206_STAGED_RUNTIME",
                  source_repository="harun5231/harun-ai-trading-office", source_commit=revision,
                  office_fix_commit=OFFICE_FIX, image=reference, image_id=round_trip["Id"],
                  registry_config_digest=registry_config_id, hosted_build_id=image_id,
                  provider_contract_sha256=CONTRACT, mode="NATIVE_DELEGATED_DIALOGUE",
                  uid=10002, native_caller_uid=10001, base_image=BASE,
                  staged_mini_image_id=ORIGINAL_STAGE_ID, stage_ops_run=47983094797,
                  stage_attestation_ops_run=47995064126, source_files=AFTER,
                  missing_key_smoke_verified=True, deployment_authorized=False)
    evidence = json.dumps(report, sort_keys=True) + "\n"
    Path("top50-hold-206-mini-image.json").write_text(evidence)
    print(evidence)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write("\n```json\n" + evidence + "```\n")


if __name__ == "__main__":
    need(sys.argv[1:] in (["--check"], ["--publish"]), "EXPLICIT_PROFILE_MODE_REQUIRED")
    overlays = inputs()
    if sys.argv[1:] == ["--publish"]:
        publish(overlays)
    else:
        print("Exact staged Mini overlays match Ops #2132 and #2135")
