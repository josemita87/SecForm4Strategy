"""Pure infrastructure clients shared across the SecForm4Strategy microservices.

The client modules are grouped by provider in ``aws``, ``vendors`` and ``store``, each named
after the service it wraps and importing that service's SDK at module level. Every subpackage
imports nothing, so a service imports only the client modules whose extras it installed
(package README). ``ports``, ``records`` and ``filings`` name the contract and need no extra.
"""

__version__ = '0.1.0'
