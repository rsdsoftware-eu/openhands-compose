"""Credential validation shared by Compose setup and API bootstrap."""
import json

DEFAULT_GO_MODEL = 'kimi-k3'


def validate_providers(config, required=False):
    codex = config.get('codex', {})
    go = config.get('opencodeGo', {})
    for name, provider in (('codex', codex), ('opencodeGo', go)):
        if not isinstance(provider, dict) or not isinstance(provider.get('enabled', False), bool):
            raise ValueError(name + ' must be an object with a boolean enabled field.')
    if codex.get('enabled'):
        try:
            auth = json.loads(codex.get('authJson', ''))
            tokens = auth.get('tokens', {})
            valid = (auth.get('auth_mode') in (None, 'chatgpt') and isinstance(tokens, dict)
                     and all(isinstance(tokens.get(k), str) and tokens[k] for k in ('access_token', 'refresh_token')))
        except (ValueError, TypeError, AttributeError):
            valid = False
        if not valid:
            raise ValueError('Codex needs a ChatGPT device sign-in or a complete auth.json with access and refresh tokens. Do not supply your account password.')
        if not isinstance(codex.get('model', ''), str):
            raise ValueError('Codex model must be a string.')
    if go.get('enabled'):
        if not isinstance(go.get('token'), str) or not go['token'].strip():
            raise ValueError('OpenCode Go requires a nonempty API token from the OpenCode Console.')
        if not isinstance(go.get('model', DEFAULT_GO_MODEL), str) or not go.get('model', DEFAULT_GO_MODEL).strip():
            raise ValueError('OpenCode Go requires a model ID.')
    enabled = [name for name, provider in (('codex', codex), ('opencode-go', go)) if provider.get('enabled')]
    if required and not enabled:
        raise ValueError('At least one credential is required: sign in to Codex or supply an OpenCode Go API token (both are allowed). Run setup with -Configure / --configure.')
    default = config.get('defaultProvider') or (enabled[0] if enabled else None)
    if default is not None and default not in enabled:
        raise ValueError('defaultProvider must select a configured provider: codex or opencode-go.')
    if codex.get('enabled') or go.get('enabled'):
        named = config.get('secrets', {})
        if 'agent_settings_diff' in config.get('settingsPatch', {}):
            raise ValueError('Use the provider blocks without overriding agent_settings_diff.')
        if codex.get('enabled') and 'CODEX_AUTH_JSON' in named:
            raise ValueError('Use codex.authJson instead of overriding CODEX_AUTH_JSON.')
        if go.get('enabled') and 'OPENCODE_AUTH_CONTENT' in named:
            raise ValueError('Use opencodeGo.token instead of overriding OPENCODE_AUTH_CONTENT.')
    return default
