"""Entry point for the standalone API; configuration is relative to the executable."""
import argparse
import json
import os
from pathlib import Path
import sys


ENV_KEYS = {
    'APP_ENV', 'DATABASE_URL', 'USE_MOCK_CHAT', 'GOOGLE_CLOUD_PROJECT',
    'GOOGLE_CLOUD_LOCATION', 'GEMINI_MODEL', 'DEVELOPER_UPLOAD_API_KEY',
    'CHAT_RATE_LIMIT', 'UPLOAD_RATE_LIMIT', 'RATE_LIMIT_WINDOW_SECONDS',
}


def main():
    root = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description='Run the standalone RAWBerry API. Stop with Ctrl+C.')
    parser.add_argument('--config', type=Path, default=root / 'config' / 'settings.json')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8000)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('--port must be between 1 and 65535')
    try:
        settings = json.loads(args.config.read_text(encoding='utf-8-sig'))
        if not isinstance(settings, dict) or any(key not in ENV_KEYS or not isinstance(value, str)
                                                 for key, value in settings.items()):
            raise ValueError('Expected an object containing supported environment names and string values.')
    except (OSError, ValueError) as exc:
        parser.error(f'Cannot load settings from {args.config}: {type(exc).__name__}. See README.txt.')
    for key, value in settings.items():
        os.environ.setdefault(key, value)

    # Import after configuration because app.main constructs its default application.
    import uvicorn
    from app.main import app

    print(f'RAWBerry API: http://{args.host}:{args.port}/docs', flush=True)
    print('Settings loaded. Existing environment variables override the JSON file.', flush=True)
    print('Default demo mode is temporary memory storage with mock chat. See README.txt.', flush=True)
    uvicorn.run(app, host=args.host, port=args.port, loop='asyncio', http='h11',
                ws='none', lifespan='on', workers=1, log_level='info')


if __name__ == '__main__':
    main()
