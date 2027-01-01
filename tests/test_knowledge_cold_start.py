"""Exercise startup without pytest collection warming the knowledge package."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("first", [
    "src.knowledge_admin.policy",
    "src.api.main",
    "src.jobs.registry",
    "src.knowledge_approval",
    "src.copilot.knowledge.retrieval",
    "src.copilot.knowledge.governance",
    "scripts.qualify_recovery",
    "scripts.eval_multilingual_retrieval",
])
def test_knowledge_entry_point_in_fresh_interpreter(first, tmp_path):
    # The policy-first and retrieval-first paths must converge on the same
    # licence policy and register type. No server, worker or drill is started.
    program = """
import importlib
import sys
sys.path.insert(0, sys.argv[1])
importlib.import_module(sys.argv[2])
from src.knowledge_admin import policy
from src import knowledge_approval as approval
from src.copilot.knowledge import retrieval

assert approval.ACTIVATABLE_LICENCES is policy.ACTIVATABLE_LICENCES
assert approval.LICENCE_CLASSES is policy.LICENCE_CLASSES
register = approval.current()
request = retrieval._LabourRequest("forecast", "skills", None, None, register)
assert request.register is register
"""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", program, str(ROOT), first],
        cwd=tmp_path,
        env={**os.environ, "COPILOT_DATA_DIR": str(tmp_path), "PYTHON_DOTENV_DISABLED": "1"},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
