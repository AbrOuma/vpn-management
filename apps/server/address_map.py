import ipaddress

# Larger networks are cut down to the blocks that are in use
MAX_CELLS = 512


def _unknown_addresses(server) -> dict:
    """Addresses used by peers that the app does not manage."""
    found = {}
    for peer in server.health.unknown_peers:
        for item in peer['allowed_ips'].split(', '):
            address, _, prefix = item.partition('/')
            if prefix == '32':
                found[ipaddress.ip_address(address)] = peer['name']
    return found


def build_address_map(server, devices) -> dict:
    """
    One cell per address in the VPN subnet, in order, so the page can show
    at a glance which addresses are free, used and connected.
    """
    network = server.network
    used    = {ipaddress.ip_address(d.ip_address): d for d in devices}
    inside  = {ip: d for ip, d in used.items() if ip in network}
    unknown = _unknown_addresses(server)

    if network.num_addresses <= MAX_CELLS:
        blocks = [network]
    else:
        found  = {ipaddress.ip_network(f'{ip}/24', strict=False) for ip in inside}
        found.add(ipaddress.ip_network(f'{server.server_ip}/24', strict=False))
        blocks = sorted(found)

    rows, cells = [], 0
    own = ipaddress.ip_address(server.server_ip)
    for block in blocks:
        block_cells = []
        for ip in block:
            if ip == own:
                kind, device = 'server', None
            elif ip in inside:
                device = inside[ip]
                kind   = device.display_status
            elif ip in (network.network_address, network.broadcast_address):
                kind, device = 'reserved', None
            elif ip in unknown:
                kind, device = 'unknown', None
            else:
                kind, device = 'free', None
            block_cells.append({'ip': str(ip), 'kind': kind, 'device': device, 'name': unknown.get(ip, '')})
        rows.append({
            'label': str(block),
            'cells': block_cells,
            'axis':  [f'.{int(block[i]) & 255}' for i in range(0, block.num_addresses, 32)],
        })
        cells += len(block_cells)
        if cells >= MAX_CELLS * 4:
            break

    total = network.num_addresses - 3
    return {
        'blocks':  rows,
        'used':    len(inside),
        'free':    total - len(inside),
        'total':   total,
        'partial': len(rows) * 256 < network.num_addresses and network.num_addresses > MAX_CELLS,
    }
