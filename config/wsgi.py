import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

application = get_wsgi_application()

# The read tools' argument models take most of a second to import, and gunicorn's `--preload`
# loads this file once for every worker. Without it the first «Küsi» question and the first
# saved answer on a statistics board (docs/adr/0281 §13) in each worker would wait for them.
import app.mcp_server.schemas  # noqa: E402, F401
