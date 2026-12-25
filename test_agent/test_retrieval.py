# Purpose: §12 step 8 — lexical Retriever (§5.3, option A: BM25,
# stdlib only) plus planner RAG wiring and driver construction.
# Scenarios: the relevant pack doc ranks first with its pack-
# relative source; empty corpus and no-match return []; top_k is
# respected; planner with a retriever writes extra_context["rag"]
# (and cites sources in its prompt), without one it is unchanged;
# generator prompt carries rag content with attribution; driver
# builds a retriever from the pack and refuses input/mcp.json loud
# while no MCP transport exists.

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "src")
)

from langchain_core.language_models.fake_chat_models import FakeListChatModel

from validation_agent.config import AgentModelConfig, Settings
from validation_agent.driver import DriverError, build_deps
from validation_agent.nodes import GraphDeps, make_planner_node
from validation_agent.prompt_engineering import build_generator_prompt
from validation_agent.retrieval import RetrievedDoc, build_retriever
from validation_agent.state import AgentState

BENCH_TASK = {
    "step": "generate_automation",
    "requirement_id": None,
    "skill": "generate-bench",
    "output": "output/automation/bench.py",
    "inputs": ["input/dut/include/window_api.h"],
}


def _pack(tmp_path):
    req = tmp_path / "input/requirements/anti_pinch.md"
    req.parent.mkdir(parents=True)
    req.write_text(
        "Anti-pinch: when window current exceeds 900mA while "
        "closing, the window reverses direction within 100ms.\n",
        encoding="utf-8",
    )
    ctx = tmp_path / "input/context/ci.md"
    ctx.parent.mkdir(parents=True)
    ctx.write_text(
        "CI runs on Jenkins agents with nightly builds and "
        "artifact archiving for every pipeline.\n",
        encoding="utf-8",
    )
    ins = tmp_path / "input/instruction/flash.md"
    ins.parent.mkdir(parents=True)
    ins.write_text(
        "Flash the ECU over CAN before running bench tests.\n",
        encoding="utf-8",
    )
    return tmp_path


def test_ranking_finds_relevant_doc_first_with_source(tmp_path):
    retriever = build_retriever(_pack(tmp_path))
    docs = retriever.retrieve("anti-pinch current reversal 900mA")
    assert docs, "expected at least one hit"
    assert docs[0].source == "input/requirements/anti_pinch.md"
    assert "900mA" in docs[0].content
    assert docs[0].score > 0
    # Scores descend; every hit is attributed.
    assert [d.score for d in docs] == sorted(
        (d.score for d in docs), reverse=True
    )
    assert all(d.source for d in docs)


def test_empty_corpus_and_no_match_return_empty(tmp_path):
    assert build_retriever(tmp_path).retrieve("window") == []
    retriever = build_retriever(_pack(tmp_path))
    assert retriever.retrieve("quantum chromodynamics lattice") == []
    assert retriever.retrieve("") == []


def test_top_k_respected(tmp_path):
    retriever = build_retriever(_pack(tmp_path))
    docs = retriever.retrieve("window current bench ci flash", top_k=2)
    assert 1 <= len(docs) <= 2
    assert retriever.retrieve("window", top_k=0) == []


class _FakeRetriever:
    def __init__(self, docs):
        self.docs = docs
        self.queries = []

    def retrieve(self, query, *, top_k=5):
        self.queries.append(query)
        return self.docs[:top_k]


class _RecordingFake(FakeListChatModel):
    prompts: list = []

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        type(self).prompts.append(
            "\n".join(str(m.content) for m in messages)
        )
        return super()._generate(messages, stop, run_manager, **kwargs)


def _planner_state(tmp_path):
    return AgentState(
        pack_root=str(tmp_path),
        requirements=[
            {"req_id": "PW-002", "description": "Anti-pinch reversal."}
        ],
        plan=None,
        generated_files=[],
        review=None,
        review_attempts={},
        human_decision=None,
        manifest=None,
        extra_context=None,
        current_step="plan",
    )


def test_planner_writes_rag_into_extra_context(tmp_path):
    fake_retriever = _FakeRetriever([
        RetrievedDoc(
            content="current exceeds 900mA, window reverses",
            source="input/requirements/anti_pinch.md",
            score=3.5,
        )
    ])
    _RecordingFake.prompts = []
    node = make_planner_node(GraphDeps(
        planner_llm=_RecordingFake(
            responses=[json.dumps({"steps": [BENCH_TASK]})]
        ),
        retriever=fake_retriever,
    ))
    update = node(_planner_state(tmp_path))
    assert update["plan"] == {"steps": [BENCH_TASK]}
    assert update["extra_context"]["rag"] == [{
        "content": "current exceeds 900mA, window reverses",
        "source": "input/requirements/anti_pinch.md",
    }]
    json.dumps(update)  # §3.5: state stays JSON-serializable
    assert fake_retriever.queries  # retrieval really happened
    # Source attribution reaches the planner prompt (§5.3).
    assert "input/requirements/anti_pinch.md" in _RecordingFake.prompts[0]


def test_planner_without_retriever_unchanged(tmp_path):
    node = make_planner_node(GraphDeps(
        planner_llm=FakeListChatModel(
            responses=[json.dumps({"steps": [BENCH_TASK]})]
        )
    ))
    update = node(_planner_state(tmp_path))
    assert update == {"plan": {"steps": [BENCH_TASK]}}


def test_planner_survives_broken_retriever(tmp_path):
    class Broken:
        def retrieve(self, query, *, top_k=5):
            raise RuntimeError("index corrupt")

    node = make_planner_node(GraphDeps(
        planner_llm=FakeListChatModel(
            responses=[json.dumps({"steps": [BENCH_TASK]})]
        ),
        retriever=Broken(),
    ))
    update = node(_planner_state(tmp_path))
    assert update == {"plan": {"steps": [BENCH_TASK]}}


def test_generator_prompt_includes_rag_with_source():
    prompt = build_generator_prompt(
        "skill text", BENCH_TASK, {}, None, None,
        rag=[{
            "content": "current exceeds 900mA, window reverses",
            "source": "input/requirements/anti_pinch.md",
        }],
    )
    assert "current exceeds 900mA" in prompt.human
    assert "source: input/requirements/anti_pinch.md" in prompt.human
    bare = build_generator_prompt("skill text", BENCH_TASK, {}, None, None)
    assert "reference material" not in bare.human


def _settings():
    role = AgentModelConfig(
        base_url="http://localhost:11434/v1", model="fake", api_key="x"
    )
    return Settings(
        models={"planner": role, "hil": role},
        temperature=0.0, max_tokens=8192, num_ctx=8192,
        llm_timeout_s=120, max_review_attempts=3, mcp_call_budget=20,
        pytest_timeout_s=600, checkpoint_path=Path(".checkpoints/x.sqlite"),
        langsmith_api_key=None,
    )


def test_driver_builds_retriever_and_no_mcp_without_config(tmp_path):
    deps = build_deps(_settings(), pack_root=_pack(tmp_path))
    assert deps.mcp_manager is None
    assert deps.retriever is not None
    docs = deps.retriever.retrieve("anti-pinch 900mA")
    assert docs and docs[0].source.endswith("anti_pinch.md")


def test_driver_refuses_mcp_json_loud_without_transport(tmp_path):
    _pack(tmp_path)
    (tmp_path / "input/mcp.json").write_text("{}", encoding="utf-8")
    with pytest.raises(DriverError, match="no MCP transport"):
        build_deps(_settings(), pack_root=tmp_path)
