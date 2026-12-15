"""«Küsi andmetelt»: questions about the register's figures in plain language (docs/adr/0260).

An add-on module. The person types a question on Statistika; the model (Claude API)
answers it by calling the read tools the MCP server already offers, run here in-process
as that person, and the answer card's table and chart are printed from what those tools
returned, never from figures the model typed.

The module is self-contained: its own tables, routes, templates and switches. Nothing
outside ``app/stats_chat`` imports it (`tests/test_stats_chat_boundary.py`); the core
names it only by string (the URL include, the installed app, the Haldus item and the
Statistika tab hook), so removing it is the list in ADR 0260 §7. Off
(``JURISTID_STATS_CHAT=0``, the default) every route answers 404, no menu entry is
drawn and no request reaches the model.
"""
