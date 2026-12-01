"""Headless browser support: the confined worker (RETRIEVAL-VALIDATION §5) and the browser provider (§8).

Needs the optional ``browser`` extra. The registered ``browser`` provider starts one worker per
session, and one more at startup to probe its profiles.
"""
