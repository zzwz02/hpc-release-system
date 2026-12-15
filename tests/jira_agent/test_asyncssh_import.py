"""Check real AsyncSSH imports in fresh processes, including cryptography 51."""
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize('module', ['antigravity_ssh', 'antigravity', 'jira_executor'])
def test_asyncssh_import_keeps_other_and_runtime_warnings(module):
    script = r"""
import importlib
import sys
import warnings
from cryptography.utils import CryptographyDeprecationWarning

message = 'DSA is deprecated and support will be removed in a future release. Use a more modern signature algorithm.'
with warnings.catch_warnings(record=True) as captured:
    warnings.simplefilter('always')
    importlib.import_module('app.integrations.agent_runtime.' + sys.argv[1])
    assert not any(isinstance(w.message, CryptographyDeprecationWarning)
                   and str(w.message).startswith('DSA is deprecated') for w in captured)
    captured.clear()
    warnings.warn('Other crypto warning', CryptographyDeprecationWarning)
    warnings.warn('Other runtime warning', RuntimeWarning)
    warnings.warn_explicit(message, CryptographyDeprecationWarning,
                          filename='runtime-dsa.py', lineno=1, module='asyncssh.crypto.dsa')
    assert [str(w.message) for w in captured] == ['Other crypto warning', 'Other runtime warning', message]
"""
    result = subprocess.run([sys.executable, '-B', '-c', script, module],
                            cwd=Path(__file__).resolve().parents[2],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
