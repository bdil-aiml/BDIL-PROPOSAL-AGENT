"""Test-only service authentication; never installs an HTTP authentication route."""
from secrets import token_urlsafe
from proposal_ai_agent.application.auth.users import authenticate_user
from proposal_ai_agent.application.auth.session import dump_session
from proposal_ai_agent.application.config import get_settings

def authenticated_session(client,email,password="test-pass-998"):
    user=authenticate_user(email,password)
    assert user is not None, "Existing auth service must accept the supplied credentials"
    csrf=token_urlsafe(32)
    client.cookies.clear()
    client.cookies.set(get_settings().session_cookie_name,dump_session({"uid":user.id,"csrf":csrf}))
    return csrf
