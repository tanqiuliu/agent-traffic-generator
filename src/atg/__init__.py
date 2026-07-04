"""ATG — Agent Traffic Generator.

Open-workload load testing for agentic systems: rate-controlled, multi-tenant,
multi-turn. See docs/design.md for the full design.
"""

from atg.cases.case import TestCase
from atg.engine.context import TxContext, current_tx
from atg.engine.controller import LoadRunner
from atg.engine.transactions import transaction
from atg.sim.simulated_user import ConversationResult, SimulatedUser
from atg.targets.base import AgentTurn, BaseTarget, InvokeResult, Session
from atg.users.user import CredentialProvider, Credentials, User

__version__ = "0.1.0"

__all__ = [
    "AgentTurn",
    "BaseTarget",
    "ConversationResult",
    "CredentialProvider",
    "Credentials",
    "InvokeResult",
    "LoadRunner",
    "Session",
    "SimulatedUser",
    "TestCase",
    "TxContext",
    "User",
    "__version__",
    "current_tx",
    "transaction",
]
