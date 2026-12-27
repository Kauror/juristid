"""Writes from an AI client: prepared, then approved and saved in Juristid (docs/adr/0189, 0234).

`operations` are the typed changes an MCP client may *propose*, each over the
canonical services the pages call. The write gateway (`mcp-writer`) stores a
proposal and reports what became of it. Its person sees it on Juristid's own
approval page and approves it there with their personal authenticator, and
that page saves the change in the same transaction. The `mcp` process never
writes; it forwards the client's request.
"""
