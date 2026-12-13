from tests.conftest import NO_RUNTIME, PORT_RANGE, claim_port, free_port

# What the kernel hands out for `bind(0)` and outgoing connections starts at 32768 on Linux.
EPHEMERAL_FLOOR = 32768


def test_a_free_port_is_below_the_ports_the_kernel_hands_out() -> None:
    assert all(port < EPHEMERAL_FLOOR for port in PORT_RANGE)
    assert free_port() in PORT_RANGE


def test_a_free_port_is_never_handed_out_twice_in_a_run() -> None:
    ports = [free_port() for _ in range(300)]

    assert len(set(ports)) == len(ports)
    assert int(NO_RUNTIME.rpartition(":")[2]) not in ports


def test_a_claimed_port_cannot_be_claimed_again() -> None:
    # The lock is on an open file, so another process that tries it is refused the same way.
    assert not claim_port(free_port())
