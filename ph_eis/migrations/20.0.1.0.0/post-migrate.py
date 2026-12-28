# Part of ph_eis. See LICENSE file for full copyright and licensing details.
"""Post-migration hook for ph_eis 20.0.1.0.0."""

import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Idempotent migration scaffold for future ph_eis schema upgrades."""
    if not version:
        return
    _logger.info("ph_eis post-migrate 20.0.1.0.0 completed (upgraded from %s).", version)
