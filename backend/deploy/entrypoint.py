"""Container-only startup checks; never approves packages or enables paid calls."""
from pathlib import Path
import os


def load_secret(name: str) -> None:
    secret_file = os.environ.get(name + '_FILE')
    if secret_file:
        # Read-only Docker secret mounts; values never enter argv or logs.
        value = Path(secret_file).read_text(encoding='utf-8').strip()
        if not value:
            raise RuntimeError(f'{name} secret file is empty')
        os.environ[name] = value


def validate_startup() -> None:
    load_secret('PROPOSAL_APP_SESSION_SECRET')
    load_secret('ANTHROPIC_API_KEY')
    secret = os.environ.get('PROPOSAL_APP_SESSION_SECRET', '')
    if len(secret) < 32 or secret.startswith('dev-insecure-'):
        raise RuntimeError('Provide a random session secret with at least 32 characters')
    if os.environ.get('APPLICATION_PROVIDER', 'anthropic') != 'anthropic':
        raise RuntimeError('This production image requires APPLICATION_PROVIDER=anthropic')
    from proposal_ai_agent.application.paths import REGISTRY_ROOT, RUNTIME_PLANS_ROOT
    from proposal_ai_agent.application.services.template_service import TemplateService
    from proposal_ai_agent.template_architecture.generation_block_planner import (
        GenerationBlockPlanStore, require_approved_production_plan)
    from proposal_ai_agent.template_architecture.registry import TemplateRegistry
    registry = TemplateRegistry(REGISTRY_ROOT)
    coordinates = registry.list()
    if not coordinates:
        raise RuntimeError('No reviewed APPROVED packages mounted')
    for family, version in coordinates:
        registry.load(family, version)  # Reject DRAFTs, changed bytes and missing decisions.
    templates = TemplateService(registry)
    selectable = templates.list_approved()
    if not selectable:
        raise RuntimeError('No ACTIVE APPROVED package is selectable')
    for row in selectable:
        require_approved_production_plan(registry.load(row.template_id, row.version),
                                         GenerationBlockPlanStore(RUNTIME_PLANS_ROOT))
    output = Path(os.environ['PROPOSAL_APP_ROOT']) / 'output'
    if not os.access(output, os.W_OK):
        raise RuntimeError('Application state volume must be writable by UID 10001')


def main():
    validate_startup()
    # One process: the current job manager and SQLite are not a distributed queue.
    os.execvp('uvicorn', ['uvicorn', 'proposal_ai_agent.api.app:app', '--host', '0.0.0.0',
        '--port', '8000', '--workers', '1', '--limit-concurrency', '32',
        '--timeout-keep-alive', '5', '--timeout-graceful-shutdown', '900'])


if __name__ == '__main__':
    main()
