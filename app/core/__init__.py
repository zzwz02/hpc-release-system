"""Shared core infrastructure for the modular monolith.

Boundary rule: ``app/core/`` must NEVER import from ``app.integrations.*``,
``app.modules.*``, ``app.services.*``, ``app.domain.*``, ``app.repositories.*``,
``app.db.*``, or ``app.api.*``.
"""
