from atg.config.schema import SimulatedUserConfig
from atg.sim.simulated_user import (
    MAX_TURNS,
    SCRIPT_END,
    SimulatedUser,
    _SimLLMClient,  # noqa: F401  (import check)
)
from atg.targets.inprocess import InProcessTarget
from atg.users.user import User
from tests import handlers

USER = User(id="sim-user")


def _cfg(**kwargs) -> SimulatedUserConfig:
    return SimulatedUserConfig.model_validate(kwargs)


async def test_scripted_conversation():
    target = InProcessTarget(handlers.chat)
    session = await target.open_session(user=USER)
    sim = SimulatedUser(_cfg(), fixed_turns=["hi", "how are you", "bye"])
    result = await sim.run(session)
    assert result.turns == 3
    assert result.termination_reason == SCRIPT_END
    assert len(result.transcript) == 6
    assert result.transcript[1]["content"] == "reply-1"


async def test_scripted_max_turns():
    target = InProcessTarget(handlers.chat)
    session = await target.open_session(user=USER)
    sim = SimulatedUser(_cfg(stop={"max_turns": 2}),
                        fixed_turns=["a", "b", "c", "d"])
    result = await sim.run(session)
    assert result.turns == 2
    assert result.termination_reason == MAX_TURNS


async def test_scripted_turn_dict_with_delay():
    target = InProcessTarget(handlers.chat)
    session = await target.open_session(user=USER)
    sim = SimulatedUser(_cfg(), fixed_turns=[{"text": "hi", "delay": 0.01}])
    result = await sim.run(session)
    assert result.turns == 1


def test_role_flip():
    transcript = [
        {"role": "user", "content": "I want a refund"},
        {"role": "assistant", "content": "Sure, what's your order id?"},
    ]
    messages = SimulatedUser._sim_messages("SYSTEM", transcript)
    assert messages[0]["role"] == "system"
    assert messages[1] == {"role": "assistant", "content": "I want a refund"}
    assert messages[2] == {"role": "user", "content": "Sure, what's your order id?"}


def test_llm_config_requires_token_budget():
    import pytest

    with pytest.raises(ValueError, match="token_budget"):
        _cfg(model={"base_url": "http://x", "name": "m"})
