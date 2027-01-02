def create(*args):
    from simulation.transport import Ports
    return Ports(*args)

def independent(system):
    # UART is full duplex. A shared USB hub can still be busy with an
    # earlier report when a subsequent host command is released.
    return system["interface"]=="uart" and all(
        link.get("port","uart")=="uart" for link in system["connections"].values())
