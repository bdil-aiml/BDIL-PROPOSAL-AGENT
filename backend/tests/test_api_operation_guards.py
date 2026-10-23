import re
from tests.test_backend_relocation import client

def test_all_registered_operations_enforce_anonymous_boundary(client):
    operations=[(method.upper(),path) for path,methods in client.app.openapi()['paths'].items() for method in methods if method in {'get','post','put','patch','delete','head','options'}]
    assert len(operations)==30
    public={'/api/health':200,'/api/auth/csrf':200,'/api/auth/login':403,'/api/auth/signup':403}
    for method,pattern in operations:
        path=re.sub(r'\{[^}]+\}','unknown',pattern)
        body={'email':'anonymous@example.test','password':'test-pass-998'}
        if pattern.endswith('/signup'):body.update(name='Anonymous',password_confirm=body['password'])
        client.cookies.clear()
        response=client.request(method,path,json=body if method in {'POST','PATCH','PUT'} else None,follow_redirects=False)
        assert response.status_code==public.get(pattern,401),(method,pattern,response.status_code)
        assert 'location' not in response.headers
