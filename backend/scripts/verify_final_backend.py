"""Run configured acceptance plus the four new modules offline."""
from pathlib import Path
import os,sys,tomllib,pytest
root=Path(__file__).resolve().parents[1];os.chdir(root);os.environ['PROPOSAL_APP_ROOT']=str(root);os.environ['PROPOSAL_APP_DB_PATH']=str(root/'output/final_acceptance.db')
config=tomllib.loads((root/'pyproject.toml').read_text(encoding='utf-8'))
files=list(dict.fromkeys(config['tool']['pytest']['ini_options']['testpaths']+['tests/test_backend_relocation.py','tests/test_json_client_api.py','tests/test_cumulative_live_budget.py','tests/test_freeform_intake.py','tests/test_final_intake_regressions.py','tests/test_isolated_qa_scope.py','tests/test_api_operation_guards.py']))
raise SystemExit(pytest.main(files+['-q','--tb=short','--basetemp',r'C:\HITANSHU\BDIL_PROPOSAL_AGENT\_t\ac','-p','no:cacheprovider','--junitxml=docs/final_completion/full_acceptance.xml']))
