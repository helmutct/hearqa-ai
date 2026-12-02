"""Live-AI streaming.

POST /v1/live-ai/stream — owns Bedrock Claude Haiku invocation, prompt
construction (template + practice + phase + topic mode), and SSE token
streaming back to the browser. Replaces the deprecated Java
``/frontend/contextual-assistance`` endpoint.
"""
