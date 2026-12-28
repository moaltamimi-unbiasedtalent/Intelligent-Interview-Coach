"""The offline demonstration journey is deterministic, passes its own checks, contacts nothing outside the process and labels every component. No provider, no network, no paid call."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("demo_offline_journey", ROOT / "scripts/demo_offline_journey.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def runs():
    mod = _load()
    with mod._Block():
        return mod.run_journey(), mod.run_journey()


def test_every_step_check_passes(runs):
    a, _ = runs
    assert a["ok"] and len(a["steps"]) == 5
    assert all(all(s["checks"].values()) for s in a["steps"])


def test_demo_cites_only_the_original_projected_skills_reference():
    from src.copilot.knowledge.requalification import load_corpus
    from src.copilot.models import KnowledgeEvidence
    from src.copilot.service import KnowledgeRetrievalResult

    demo = _load()
    doc = next(d for d in load_corpus()["fixture"]["documents"] if d["id"] == "d_skills_en")
    item = KnowledgeEvidence(evidence_id=doc["id"], text=doc["text"], source_id=doc["source_id"],
                             source_title=doc["title"], source_url=doc["source_url"], evidence_type="narrative")
    citation = item.to_citation("[7]")
    result = KnowledgeRetrievalResult(evidence=[item], citations=[citation])
    visible = {"marker": "[7]", "title": doc["title"], "source": doc["source_url"]}
    other = {"marker": "[3]", "title": "Another document", "source": "https://fixtures.invalid/other"}
    assert demo._skills_marker(result, [other, visible], doc) == "[7]"
    assert demo._skills_marker(result, [other], doc) is None
    assert demo._skills_marker(result, [dict(visible, marker="[1]")], doc) is None
    assert demo._skills_marker(result, [dict(visible, source=other["source"])], doc) is None
    assert demo._skills_marker(result, [dict(other, marker="[7]"), visible], doc) is None
    assert demo._skills_marker(result, [visible], dict(doc, text="Unrelated evidence")) is None
    mismatched = citation.model_copy(update={"chunk_id": "unrelated"})
    wrong_pair = KnowledgeRetrievalResult(evidence=[item], citations=[mismatched])
    assert demo._skills_marker(wrong_pair, [visible], doc) is None
    for bad in (None, ["[7]"], [{}], [visible, None], [dict(visible, page=1)]):
        assert demo._skills_marker(result, bad, doc) is None
    for marker in ("[0]", "[7] suffix", "[a]", "[7][9]", "[07]"):
        malformed = KnowledgeRetrievalResult(evidence=[item], citations=[item.to_citation(marker)])
        assert demo._skills_marker(malformed, [dict(visible, marker=marker)], doc) is None


def _assert_only_failure(journey, step, check):
    assert not journey["ok"]
    checks = [(s["step"], name, ok) for s in journey["steps"] for name, ok in s["checks"].items()]
    assert len(checks) == 15
    assert [(number, name) for number, name, ok in checks if not ok] == [(step, check)]


@pytest.mark.parametrize("tasks", [
    [],
    ["Check data dictionaries", "Maintain field names", "Validate schemas"],
    ["Do not clean or prepare data", "Do not build dashboards", "Do not communicate findings"],
    ["Clean and prepare data", "Build dashboards"],
], ids=["missing", "unrelated", "contradicted", "incomplete"])
def test_direct_answer_withholds_unsupported_tasks(monkeypatch, tasks):
    from src.copilot.knowledge import requalification
    from src.copilot.service import CareerIntelligenceService

    demo = _load()
    corpus = requalification.load_corpus()
    next(o for o in corpus["fixture"]["occupations"] if o["code"] == "fx:da")["tasks"] = tasks
    monkeypatch.setattr(requalification, "load_corpus", lambda: corpus)
    original = CareerIntelligenceService.answer
    answers = []

    def observe(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        answers.append(result)
        return result

    monkeypatch.setattr(CareerIntelligenceService, "answer", observe)
    with demo._Block():
        journey = demo.run_journey()
    _assert_only_failure(journey, 3, "supported_answer_cited")
    assert answers[0].trace.response_class.startswith("ABSTENTION")
    assert "builds dashboards" not in answers[0].answer and not answers[0].citations
    assert any(item.evidence_id == "d_skills_en" for item in answers[0].response.evidence)


@pytest.mark.parametrize("change", ["negated", "quoted", "unrelated", "technology", "truncated", "source", "missing"])
def test_preparation_rejects_changed_skills_evidence(monkeypatch, change):
    from src.copilot.knowledge import requalification

    demo = _load()
    corpus = requalification.load_corpus()
    doc = next(d for d in corpus["fixture"]["documents"] if d["id"] == "d_skills_en")
    text = doc["text"]
    if change == "missing":
        corpus["fixture"]["documents"].remove(doc)
    elif change == "source":
        doc["source_url"] = "https://fixtures.invalid/unrelated"
    else:
        doc["text"] = {
            "negated": "The following statement is false: " + text,
            "quoted": f'An unverified quotation: "{text}"',
            "unrelated": "Data analysts organise team meetings and hold peer reviews.",
            "technology": text.replace("SQL", "COBOL"),
            "truncated": text.split(". ")[0] + ".",
        }[change]
    monkeypatch.setattr(requalification, "load_corpus", lambda: corpus)
    with demo._Block():
        journey = demo.run_journey()
    _assert_only_failure(journey, 2, "citation_matches_evidence")
    assert "Data analysts need SQL for querying databases" not in journey["transcript"]


def test_malformed_tool_observations_cannot_supply_a_reference():
    from langchain_core.messages import ToolMessage

    demo = _load()
    model = demo._scripted_agent_model([], lambda refs: "cited" if refs else "withheld")
    for payload in ("not JSON", "null", "[]", "{}", '{"citations": null}'):
        assert model.invoke([ToolMessage(content=payload, tool_call_id="demo")]).content == "withheld"


def test_direct_task_reference_follows_the_original_marker_and_record():
    from types import SimpleNamespace

    from src.copilot.knowledge.requalification import load_corpus, temp_world

    demo = _load()
    corpus = load_corpus()
    with demo._Block(), temp_world(corpus) as world:
        result = world.service().retrieve_evidence("What does a Data Analyst do?")
    task = next(item for item in result.evidence if item.evidence_id == "fx:da:tasks")
    skills = next(item for item in result.evidence if item.evidence_id == "d_skills_en")
    block = "[STRUCTURED ROLE EVIDENCE] (data, cite with [n])\n[7] " + task.text
    messages = [{"role": "user", "content": block}]
    assert demo._task_marker(corpus["fixture"], messages) == "[7]"
    assert demo._task_marker(corpus["fixture"], messages * 2) is None
    response = SimpleNamespace(evidence=[skills, task], citations=[task.to_citation("[7]")])
    assert demo._task_cited(response, "[7]")
    for citations in ([], [skills.to_citation("[7]")], [task.to_citation("[1]")]):
        response.citations = citations
        assert not demo._task_cited(response, "[7]")
    for field in ("evidence_id", "occupation_code", "occupation_title", "source_id", "source_title", "source_url", "publisher", "text"):
        wrong = task.model_copy(update={field: "unrelated"})
        response.evidence, response.citations = [wrong], [wrong.to_citation("[7]")]
        assert not demo._task_cited(response, "[7]")
    response.evidence, response.citations = [task, task], [task.to_citation("[7]")]
    assert not demo._task_cited(response, "[7]")


def test_the_journey_is_deterministic(runs):
    a, b = runs
    assert a["transcript_sha256"] == b["transcript_sha256"]


def test_every_step_labels_its_components_real_mocked_or_disabled(runs):
    a, _ = runs
    for s in a["steps"]:
        assert s["components"] and all(any(w in v for w in ("REAL", "MOCKED", "DISABLED", "available")) for v in s["components"].values())
    assert any("MOCKED" in v for s in a["steps"] for v in s["components"].values())


def test_the_demonstration_data_is_synthetic():
    d = json.loads((ROOT / "evaluations/demo/synthetic_demo_candidate.json").read_text())
    assert "SYNTHETIC" in d["note"] and d["candidate"]["email"].endswith(".invalid") and "fictional" in d["opportunity"]["company_name"]


def test_the_committed_transcript_is_a_passing_run_without_secrets_or_paths():
    t = (ROOT / "docs/capstone/submission/DEMO_TRANSCRIPT_OFFLINE.md").read_text()
    assert "All checks passed: True" in t and "FAIL" not in t
    assert "sk-or-" not in t and "/Users/" not in t and "/Volumes/" not in t


def test_the_demo_blocks_any_external_request():
    import httpx

    mod = _load()
    with mod._Block():
        with pytest.raises(RuntimeError):
            httpx.Client().send(httpx.Request("GET", "https://openrouter.ai/api/v1/models"))
