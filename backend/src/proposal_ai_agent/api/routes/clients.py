"""JSON client access to existing authentication and administration services."""
from __future__ import annotations
import hashlib,time
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException,Request,Response,UploadFile,File,Form
from pydantic import BaseModel,ConfigDict,Field
from proposal_ai_agent.application.auth import users
from proposal_ai_agent.application.auth.csrf import validate_csrf,new_csrf_token
from proposal_ai_agent.application.auth.service import get_current_user
from proposal_ai_agent.application.config import get_settings
from proposal_ai_agent.application.persistence.db import transaction
from proposal_ai_agent.application.services import account_admin_service as accounts
from proposal_ai_agent.application.services import template_admin_service as templates
from proposal_ai_agent.application.services import guided_review_service as guided

router=APIRouter(tags=['client-access'])
class Body(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=False)
class Login(Body):
    email:str=Field(min_length=3,max_length=320)
    password:str=Field(min_length=1,max_length=1024)
class Signup(Login):
    name:str=Field(min_length=1,max_length=200)
    password_confirm:str=Field(min_length=1,max_length=1024)
class MappingCorrection(Body):
    display_name:str|None=None
    new_slot_id:str|None=None
    semantic_role:str|None=None
    content_type:str|None=None
    purpose:str|None=None
    required_facts:str|None=None
    coverage_requirements:str|None=None
    value_owner:str|None=None
    required:bool|None=None
    table_decision:str|None=None
    confirm:bool=False

def actor(request:Request):
    user=get_current_user(request)
    if user is None:raise HTTPException(401,'Authentication required')
    return user

def admin(user=Depends(actor)):
    if user.role is not users.Role.ADMIN:raise HTTPException(403,'Administrator access required')
    return user

def csrf(request):
    if not validate_csrf(request,request.headers.get(get_settings().csrf_header_name)):
        raise HTTPException(403,'Invalid or missing CSRF token')

@router.get('/api/auth/csrf')
def csrf_token(request:Request):
    return {'csrf_token':request.state.csrf_token}

@router.post('/api/auth/login')
def login(body:Login,request:Request):
    csrf(request)
    key=hashlib.sha256((body.email.strip().casefold()+'|'+(request.client.host if request.client else 'unknown')).encode()).hexdigest()
    now=time.time()
    with transaction() as db:
        db.execute('CREATE TABLE IF NOT EXISTS json_auth_attempts (identity TEXT NOT NULL, created REAL NOT NULL)')
        db.execute('DELETE FROM json_auth_attempts WHERE created < ?', (now-900,))
        if db.execute('SELECT count(*) FROM json_auth_attempts WHERE identity=?',(key,)).fetchone()[0]>=5:
            raise HTTPException(429,'Too many login attempts; retry later')
        db.execute('INSERT INTO json_auth_attempts VALUES (?,?)',(key,now))
    user=users.authenticate_user(body.email,body.password)
    if user is None:raise HTTPException(401,'Invalid credentials or account unavailable')
    with transaction() as db:db.execute('DELETE FROM json_auth_attempts WHERE identity=?',(key,))
    token=new_csrf_token()
    request.state.session_payload={'uid':user.id,'csrf':token}
    users.touch_last_login(user.id)
    return {'user':users.public_user_dict(user),'csrf_token':token}

@router.post('/api/auth/signup',status_code=201)
def signup(body:Signup,request:Request):
    csrf(request)
    try:user=users.register_public_signup(**body.model_dump())
    except ValueError:raise HTTPException(400,'Invalid signup details or account already registered') from None
    return users.public_user_dict(user)

@router.get('/api/auth/me')
def me(request:Request,user=Depends(actor)):
    return {'user':users.public_user_dict(user),'csrf_token':request.state.csrf_token}

@router.post('/api/auth/logout',status_code=204)
def logout(request:Request,user=Depends(actor)):
    request.state.clear_session=True
    return Response(status_code=204)

@router.get('/api/admin/users')
def list_users(user=Depends(admin)):
    return [users.public_user_dict(u) for u in users.list_users()]

@router.post('/api/admin/users/{user_id}/{action}')
def account_action(user_id:str,action:Literal['approve','reject','activate','deactivate','promote','demote'],user=Depends(admin)):
    functions={'approve':accounts.approve_user,'reject':accounts.reject_user,'activate':accounts.activate_user,'deactivate':accounts.deactivate_user,'promote':accounts.promote_to_admin,'demote':accounts.demote_to_user}
    return users.public_user_dict(functions[action](actor=user,target_user_id=user_id))

@router.post('/api/admin/templates/upload',status_code=201)
async def upload(file:UploadFile=File(...),template_id:str=Form(...),version:str=Form(...),display_name:str=Form(...),user=Depends(admin)):
    try:
        content=await file.read(get_settings().template_upload_max_bytes+1)
        return templates.upload_template(actor=user,display_name=display_name,template_id=template_id,version=version,filename=file.filename or '',content=content)
    finally:await file.close()

@router.get('/api/admin/templates/{template_id}/{version}/mapping')
def mapping(template_id:str,version:str,user=Depends(admin)):
    return guided.load_guided_review_page(template_id=template_id,version=version)

@router.patch('/api/admin/templates/{template_id}/{version}/mapping/{slot_id}')
def mapping_update(template_id:str,version:str,slot_id:str,body:MappingCorrection,user=Depends(admin)):
    return guided.update_guided_slot(actor=user,template_id=template_id,version=version,slot_id=slot_id,**body.model_dump(exclude_unset=True))

@router.post('/api/admin/templates/{template_id}/{version}/{action}')
def template_action(template_id:str,version:str,action:Literal['inspect','start-review','validate-review','save-review','compile','validate','approve','activate'],user=Depends(admin)):
    functions={'inspect':templates.inspect_template,'start-review':guided.seed_guided_review_from_named_tokens,'validate-review':guided.validate_guided_review,'save-review':guided.save_guided_review,'compile':templates.compile_template,'validate':templates.validate_template,'approve':templates.approve_template,'activate':templates.activate_template}
    return functions[action](actor=user,template_id=template_id,version=version)
