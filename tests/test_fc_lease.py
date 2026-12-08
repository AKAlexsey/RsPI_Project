"""swarm.fc.lease: one lease, a token, a TTL renewed by every lease command, expiry and release as events (contract §4.2, D4 §8.3)."""

import math

import pytest

from swarm.bus import BadArg, LeaseHeld, LeaseRequired
from swarm.fc import lease as lease_mod
from swarm.fc.lease import EXPIRED, RELEASED, Lease, LeaseEvent


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def lease(clock):
    return Lease(1.0, clock)


def test_acquire_gives_a_random_token_and_the_default_ttl(lease):
    got = lease.acquire("demo")
    assert got["ttl_s"] == 1.0 and len(got["lease"]) == 16 and int(got["lease"], 16) >= 0
    other = Lease(1.0, Clock())
    assert other.acquire("demo")["lease"] != got["lease"]


def test_status_reports_client_and_remaining_time(lease, clock):
    assert lease.status() is None
    lease.acquire("demo", 2.0)
    clock.t += 0.5
    assert lease.status() == {"client": "demo", "expires_in_s": pytest.approx(1.5)}


def test_a_second_client_gets_lease_held_with_held_by(lease):
    lease.acquire("first")
    with pytest.raises(LeaseHeld) as err:
        lease.acquire("second")
    assert err.value.code == "lease_held" and err.value.details == {"held_by": "first"}


def test_the_same_client_name_does_not_get_a_second_lease(lease):
    lease.acquire("same")
    with pytest.raises(LeaseHeld) as err:
        lease.acquire("same")
    assert err.value.details == {"held_by": "same"}


def test_check_renews(lease, clock):
    token = lease.acquire("demo", 1.0)["lease"]
    for _ in range(5):                       # 5 x 0.8 s > the 1 s TTL: only the renewals keep it
        clock.t += 0.8
        lease.check(token)
    assert lease.status()["expires_in_s"] == pytest.approx(1.0)
    assert lease.poll() == []


def test_renew_returns_the_ttl(lease, clock):
    token = lease.acquire("demo", 1.5)["lease"]
    clock.t += 1.0
    assert lease.renew(token) == {"expires_in_s": 1.5}
    assert lease.status()["expires_in_s"] == pytest.approx(1.5)


def test_no_lease_is_lease_required(lease):
    for call in (lease.check, lease.renew, lease.release):
        with pytest.raises(LeaseRequired) as err:
            call("anything")
        assert err.value.code == "lease_required"


@pytest.mark.parametrize("token", [None, "", "wrong", 123, ["x"]])
def test_a_missing_or_wrong_token_is_lease_held_with_held_by(lease, token):
    lease.acquire("owner")
    for call in (lease.check, lease.renew, lease.release):
        with pytest.raises(LeaseHeld) as err:
            call(token)
        assert err.value.details == {"held_by": "owner"}
    assert lease.status() is not None        # a wrong token neither renews nor releases


def test_a_wrong_token_does_not_renew(lease, clock):
    lease.acquire("owner", 1.0)
    clock.t += 0.9
    with pytest.raises(LeaseHeld):
        lease.check("wrong")
    clock.t += 0.2
    assert lease.status() is None


def test_release_clears_and_reports_an_event(lease):
    token = lease.acquire("demo")["lease"]
    assert lease.release(token) is None
    assert lease.status() is None
    assert lease.poll() == [LeaseEvent(RELEASED, "demo")]
    assert lease.poll() == []                # each event once
    with pytest.raises(LeaseRequired):
        lease.check(token)
    assert lease.acquire("next")["lease"] != token


def test_expiry_is_an_event_once_and_the_token_is_dead(lease, clock):
    token = lease.acquire("demo", 1.0)["lease"]
    clock.t += 0.99
    assert lease.poll() == []
    clock.t += 0.01
    assert lease.poll() == [LeaseEvent(EXPIRED, "demo")]
    assert lease.poll() == []
    assert lease.status() is None
    with pytest.raises(LeaseRequired):
        lease.check(token)


def test_a_command_after_expiry_is_lease_required_even_before_poll(lease, clock):
    token = lease.acquire("demo", 0.2)["lease"]
    clock.t += 0.5
    with pytest.raises(LeaseRequired):
        lease.renew(token)
    assert lease.poll() == [LeaseEvent(EXPIRED, "demo")]      # the event is not lost


def test_a_new_client_can_acquire_after_expiry_and_both_events_are_kept(lease, clock):
    lease.acquire("old", 0.2)
    clock.t += 0.3
    got = lease.acquire("new")
    assert lease.status()["client"] == "new" and got["ttl_s"] == 1.0
    assert lease.poll() == [LeaseEvent(EXPIRED, "old")]


def test_the_default_ttl_is_a_parameter(clock):
    assert Lease(0.4, clock).acquire("demo")["ttl_s"] == 0.4


@pytest.mark.parametrize("ttl", [0.2, 2.0, 1, 2])
def test_the_ttl_bounds_are_accepted(lease, ttl):
    assert lease.acquire("demo", ttl)["ttl_s"] == float(ttl)


@pytest.mark.parametrize("ttl", [0.19, 2.01, 0, -1, math.nan, math.inf, True, "1.0", [1]])
def test_a_ttl_outside_the_bounds_is_bad_arg(lease, ttl):
    with pytest.raises(BadArg, match="ttl_s"):
        lease.acquire("demo", ttl)
    assert lease.status() is None


@pytest.mark.parametrize("client", [None, "", "   ", 5, ["a"]])
def test_the_client_must_be_a_non_empty_string(lease, client):
    with pytest.raises(BadArg, match="client"):
        lease.acquire(client)


def test_bad_arg_wins_over_lease_held(lease):
    lease.acquire("first")
    with pytest.raises(BadArg):
        lease.acquire("second", 9)
    with pytest.raises(BadArg):
        lease.acquire("")


def test_the_module_bounds_match_the_contract():
    assert (lease_mod.TTL_MIN_S, lease_mod.TTL_MAX_S) == (0.2, 2.0)
