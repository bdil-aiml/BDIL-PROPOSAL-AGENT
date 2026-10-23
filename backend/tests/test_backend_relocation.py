"""Backend-only regression checks; no UI or provider requests."""
import importlib.metadata
import json
import sysconfig
from pathlib import Path
import pytest

@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setenv("PROPOSAL_APP_DB_PATH",str(tmp_path/"backend.db"))
    monkeypatch.setenv("PROPOSAL_APP_DEV_HOME_BYPASS","1")
    from proposal_ai_agent.application.config import reset_settings_cache
    from proposal_ai_agent.application.persistence.db import reset_db_state
    reset_settings_cache();reset_db_state()
    from proposal_ai_agent.api.app import create_app
    from fastapi.testclient import TestClient
    with TestClient(create_app(),client=("127.0.0.1",12345)) as c:yield c
    reset_settings_cache();reset_db_state()

def test_backend_import_root():
    import proposal_ai_agent
    expected=Path(__file__).resolve().parents[1]/"src/proposal_ai_agent"
    assert list(proposal_ai_agent.__path__)==[str(expected)]
    dist=next(d for d in importlib.metadata.distributions(path=[sysconfig.get_path("purelib")]) if d.metadata["Name"]=="proposal-ai-agent")
    direct=json.loads(dist.read_text("direct_url.json"))
    assert direct["dir_info"]["editable"] is True
    assert direct["url"]==expected.parents[1].as_uri()

def test_deleted_login_does_not_receive_auth_redirects_or_guest_access(client):
    for path in ["/", "/login", "/docs", "/api/proposals/"+"a"*32]:
        response=client.get(path,follow_redirects=False)
        assert response.status_code==401,(path,response.status_code)
        assert "location" not in response.headers

def test_existing_signed_session_and_csrf_remain_enforced(client):
    from proposal_ai_agent.application.auth.users import create_user,Role
    from proposal_ai_agent.application.auth.session import dump_session
    from proposal_ai_agent.application.config import get_settings
    user=create_user(name="Backend test",email="backend@example.test",password="test-pass-998",role=Role.ADMIN)
    client.cookies.set(get_settings().session_cookie_name,dump_session({"uid":user.id,"csrf":"backend-test-token"}))
    assert client.get("/api/usage").status_code==200
    assert client.post("/api/proposals",json={}).status_code==403
    assert client.post("/api/proposals",json={},headers={"X-CSRF-Token":"backend-test-token"}).status_code==422
    client.cookies.clear()
    client.cookies.set(get_settings().session_cookie_name,"tampered")
    assert client.get("/api/usage").status_code==401
