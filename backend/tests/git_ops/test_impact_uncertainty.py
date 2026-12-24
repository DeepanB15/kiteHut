"""Milestone 4: impact reporting with uncertain relationships."""

from __future__ import annotations

import json

from app.git_ops.impact_service import ImpactWorkflowOptions, create_impact_workflow


def _report(repo, **options):
    return create_impact_workflow(
        repo.root, ImpactWorkflowOptions(**options)
    ).run().to_dict()


def test_confirmed_dependency_behaviour_is_unchanged(repo_factory):
    repo = repo_factory(
        {
            "core.py": "def compute(x):\n    return x * 2\n",
            "api.py": (
                "from core import compute\n\n"
                "def run(value):\n"
                "    return compute(value)\n"
            ),
        }
    )
    repo.write("core.py", "def compute(x):\n    return x * 3\n")

    payload = _report(repo)

    combined = json.dumps(
        [*payload["direct_impacts"], *payload["transitive_impacts"]]
    )
    assert "api.py" in combined
    assert payload["summary"]["unknown_impact_count"] == 0


def test_external_dependency_is_not_reported_as_unknown_impact(repo_factory):
    repo = repo_factory(
        {
            "core.py": "def compute(x):\n    return x * 2\n",
            "ext.py": (
                "import requests\n\n"
                "def hello():\n"
                "    return 'v1'\n"
            ),
        }
    )
    repo.write(
        "ext.py",
        "import requests\n\ndef hello():\n    return 'v2'\n",
    )

    payload = _report(repo)
    graph = payload["graph"]

    assert all(
        record["resolution"] != "external"
        for record in graph["unknown_impacts"]
    )
    assert not [
        record
        for record in graph["unknown_impacts"]
        if record["target_expression"] == "requests"
    ]
    assert "unknown_impacts" not in payload


def test_incoming_uncertain_relationship_pointing_at_changed_symbol(repo_factory):
    repo = repo_factory(
        {
            "pkg/__init__.py": "",
            "pkg/mod.py": "def compute(x):\n    return x\n",
            "pkg/mod/__init__.py": "def compute(x):\n    return x\n",
            "caller.py": (
                "from pkg.mod import compute\n\n"
                "def run(x):\n"
                "    return compute(x)\n"
            ),
        }
    )
    repo.write("pkg/mod.py", "def compute(x):\n    return x + 1\n")

    payload = _report(repo)
    graph = payload["graph"]
    records = graph["unknown_impacts"]

    incoming = [
        record
        for record in records
        if record["path"] == "caller.py"
        and "incoming_uncertain" in record.get("scope", [])
    ]
    assert incoming
    changed_symbol_ids = {
        symbol["node_id"] for symbol in payload["changed_symbols"]
    }
    assert any(
        set(record["candidate_ids"]) & changed_symbol_ids
        for record in incoming
    )
    # Uncertain relationships never become confirmed dependency paths.
    combined = json.dumps(
        [*payload["direct_impacts"], *payload["transitive_impacts"]]
    )
    assert "caller.py" not in combined
    assert graph["unknown_impact_count"] == len(records)
    assert graph["unknown_impacts_truncated"] is False
    assert "unknown_impacts" not in payload
    assert payload["summary"]["unknown_impact_count"] == len(records)


def test_unknown_impact_truncation_is_deterministic(repo_factory):
    repo = repo_factory(
        {
            "uncertain.py": (
                "def one():\n"
                "    return missing_a()\n\n"
                "def two():\n"
                "    return missing_b()\n"
            ),
        }
    )
    repo.write(
        "uncertain.py",
        "def one():\n"
        "    return missing_a()\n\n"
        "def two():\n"
        "    return missing_b()\n\n"
        "# changed\n",
    )

    first = _report(repo, max_results=1)["graph"]
    second = _report(repo, max_results=1)["graph"]

    assert first["unknown_impacts_truncated"] is True
    assert len(first["unknown_impacts"]) == 1
    assert first["unknown_impacts"] == second["unknown_impacts"]
    assert first["unknown_impacts"][0]["target_expression"] == "missing_a"
    full = _report(repo, max_results=10)["graph"]
    assert full["unknown_impacts_truncated"] is False
    assert len(full["unknown_impacts"]) == 2
    assert first["unknown_impacts"][0] == full["unknown_impacts"][0]
