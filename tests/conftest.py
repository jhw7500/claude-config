import socket

import pytest


@pytest.fixture
def reserved_port():
    """Hold a loopback port for the whole test so that no other process is given it.

    Closing the socket and passing on the number lets anyone take the port before the program under test
    opens it. On Linux a listener that sets SO_REUSEADDR, as .NET does, can still open a port that this
    socket holds, because this one sets the option too and never listens.
    """
    with socket.socket() as holder:
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        holder.bind(("127.0.0.1", 0))
        yield holder.getsockname()[1]
