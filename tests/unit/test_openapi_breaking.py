import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
# The script imports its sibling build_version, as it does when run as `python scripts/openapi_breaking.py`.
sys.path.append(str(_SCRIPTS))
_spec = importlib.util.spec_from_file_location("openapi_breaking", _SCRIPTS / "openapi_breaking.py")
openapi_breaking = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(openapi_breaking)

OASDIFF = os.environ.get("OASDIFF") or shutil.which("oasdiff")


@pytest.fixture
def oasdiff():
    """CI's `api-schema` job installs oasdiff and requires these tests; elsewhere they run when it is installed."""
    if OASDIFF is None:
        if os.environ.get("OASDIFF_REQUIRED"):
            pytest.fail("oasdiff is required but not installed")
        pytest.skip("oasdiff is not installed")
    return OASDIFF


def spec(paths: dict | None = None) -> str:
    return json.dumps({"openapi": "3.0.3", "info": {"title": "t", "version": "1"}, "paths": paths or {}})


def operation(*, properties: tuple[str, ...] = (), parameters: tuple[str, ...] = (), deprecated: bool = False):
    schema = {"type": "object", "properties": {name: {"type": "string"} for name in properties}}
    return {
        "get": {
            "deprecated": deprecated,
            "parameters": [{"name": name, "in": "query", "schema": {"type": "string"}} for name in parameters],
            "responses": {"200": {"description": "ok", "content": {"application/json": {"schema": schema}}}},
        }
    }


BASE = spec({"/genres/": operation(properties=("name", "color"), parameters=("search",)), "/songs/": operation()})


def git(root: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "-C", str(root), *identity, *args], check=True, capture_output=True)


def release(root: Path, tag: str, contract: str | None) -> None:
    if contract is None:
        (root / "openapi.yaml").unlink(missing_ok=True)
    else:
        (root / "openapi.yaml").write_text(contract, encoding="utf-8")
    git(root, "add", "--all")
    git(root, "commit", "--allow-empty", "-m", tag)
    git(root, "-c", "tag.gpgsign=false", "tag", tag)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "--quiet")
    return tmp_path


def run(repo: Path, contract: str, planned: str, oasdiff: str) -> int:
    (repo / "openapi.yaml").write_text(contract, encoding="utf-8")
    (repo / ".github").mkdir(exist_ok=True)
    (repo / ".github/api-client-release-plan.json").write_text(json.dumps({"apiVersion": planned}), encoding="utf-8")
    return openapi_breaking.main(["--root", str(repo), "--oasdiff", oasdiff])


def test_additive_change_passes(repo, oasdiff):
    release(repo, "v19.0.0", BASE)
    contract = json.loads(BASE)
    contract["paths"]["/artists/"] = operation()
    contract["paths"]["/genres/"] = operation(properties=("name", "color", "scene"), parameters=("search", "scene"))

    assert run(repo, json.dumps(contract), "19.1.0", oasdiff) == 0


@pytest.mark.parametrize(
    ("fields", "values", "required"),
    [
        pytest.param(("kind",), ["a", "b"], [], id="enum value"),
        pytest.param(("kind", "scene"), ["a"], [], id="optional field"),
        pytest.param(("kind", "scene"), ["a"], ["scene"], id="required field"),
    ],
)
def test_addition_to_a_closed_response_passes(repo, oasdiff, fields, values, required):
    def closed(names: tuple[str, ...], kinds: list[str], required_names: list[str]) -> str:
        contract = json.loads(spec({"/genres/": operation(properties=names)}))
        schema = contract["paths"]["/genres/"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        schema["additionalProperties"] = False
        schema["required"] = required_names
        schema["properties"]["kind"]["enum"] = kinds
        return json.dumps(contract)

    release(repo, "v19.0.0", closed(("kind",), ["a"], []))

    assert run(repo, closed(fields, values, required), "19.1.0", oasdiff) == 0


@pytest.mark.parametrize(
    "contract",
    [
        pytest.param(spec({"/genres/": operation(properties=("name", "color"), parameters=("search",))}), id="route"),
        pytest.param(
            spec({"/genres/": operation(properties=("name",), parameters=("search",)), "/songs/": operation()}),
            id="optional response field",
        ),
        pytest.param(
            spec({"/genres/": operation(properties=("name", "color")), "/songs/": operation()}), id="query parameter"
        ),
    ],
)
def test_removal_needs_a_planned_major(repo, oasdiff, contract):
    release(repo, "v19.0.0", BASE)

    assert run(repo, contract, "19.1.0", oasdiff) == 1
    assert run(repo, contract, "20.0.0", oasdiff) == 0


def test_removing_a_deprecated_route_still_needs_a_major(repo, oasdiff):
    release(repo, "v19.0.0", spec({"/songs/": operation(deprecated=True)}))

    assert run(repo, spec(), "19.1.0", oasdiff) == 1


def test_changed_request_pattern_needs_a_planned_major(repo, oasdiff):
    def with_pattern(pattern: str) -> str:
        contract = json.loads(BASE)
        contract["paths"]["/genres/"]["get"]["parameters"][0]["schema"]["pattern"] = pattern
        return json.dumps(contract)

    release(repo, "v19.0.0", with_pattern("^[a-z]+$"))

    assert run(repo, with_pattern("^a$"), "19.1.0", oasdiff) == 1


def test_baseline_is_the_highest_release_tag(repo, oasdiff, capsys):
    release(repo, "v9.0.0", spec({"/old/": operation()}))
    release(repo, "v19.0.0", BASE)
    release(repo, "contracts-v99.0.0", spec())
    release(repo, "api-client-v99.0.0", spec())
    release(repo, "v99.0.0-rc.1", spec())

    assert run(repo, BASE, "19.0.0", oasdiff) == 0
    assert "compatible with v19.0.0" in capsys.readouterr().out


def test_unreadable_contract_fails_even_with_a_planned_major(repo, oasdiff, capsys):
    release(repo, "v19.0.0", BASE)

    assert run(repo, "nonsense: [", "20.0.0", oasdiff) == 1
    assert "oasdiff failed" in capsys.readouterr().err


def test_missing_oasdiff_fails(repo):
    release(repo, "v19.0.0", BASE)

    assert run(repo, BASE, "19.0.0", str(repo / "no-oasdiff")) == 1


def test_last_release_without_contract_passes_with_a_notice(repo, capsys):
    release(repo, "v18.0.1", None)

    assert run(repo, BASE, "19.0.0", "oasdiff") == 0
    assert "no baseline" in capsys.readouterr().out


def test_later_release_without_contract_fails(repo, capsys):
    release(repo, "v19.0.0", None)

    assert run(repo, BASE, "19.0.0", "oasdiff") == 1
    assert "v19.0.0 has no openapi.yaml" in capsys.readouterr().err


def test_checkout_without_release_tags_fails(repo, capsys):
    release(repo, "contracts-v0.8.0", BASE)

    assert run(repo, BASE, "19.0.0", "oasdiff") == 1
    assert "must fetch tags" in capsys.readouterr().err
