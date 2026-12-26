import base64
import io
import re
from ipaddress import ip_network

import qrcode
from django.template.loader import render_to_string

from wireguard.errors import ConfigProblem
from wireguard.key_manager import decrypt


def _split_networks(device) -> list:
    """
    What a device sends through the VPN when the rest of its traffic does not.
    A device in a limited group gets the networks of its own rules.
    """
    group    = device.limited_group
    networks = [device.server.network]
    wanted   = [r.network for r in group.rules.all()] if group else [ip_network(n) for n in device.server.extra_routes]
    for network in wanted:
        # A device must not send its own LAN through the tunnel
        is_own = str(network) in device.extra_networks
        if not is_own and not any(network.version == n.version and network.subnet_of(n) for n in networks):
            networks.append(network)
    return [str(n) for n in networks]


def generate_client_config(device) -> str:
    """The WireGuard config file for the device, as plain text."""
    server = device.server
    if not device.has_config:
        raise ConfigProblem(
            f'{device.name} was imported, so its private key only exists on the device. '
            'Add a new device if you need a config file.'
        )
    if not server or not server.public_key:
        raise ConfigProblem('The server public key is not known yet. Check the server connection first.')

    host = server.public_ip or server.ssh_host
    return render_to_string('wireguard/client.conf', {
        'device':        device,
        'server':        server,
        # The IPv6 part keeps IPv6 traffic from going around the VPN
        'allowed_ips':   '0.0.0.0/0, ::/0' if device.sends_all_traffic else ', '.join(_split_networks(device)),
        'endpoint':      f'[{host}]:{server.listen_port}' if ':' in host else f'{host}:{server.listen_port}',
        'private_key':   decrypt(device.private_key_encrypted),
        'preshared_key': decrypt(device.preshared_key_encrypted) if device.preshared_key_encrypted else '',
    })


def config_filename(device) -> str:
    """WireGuard uses the file name as tunnel name and allows 15 characters."""
    name = re.sub(r'[^a-zA-Z0-9_=+.-]+', '-', device.name).strip('-.')[:15].strip('-.')
    return f'{name or "vpn"}.conf'


def generate_qr_code(config_text: str) -> str:
    """
    Generate a QR code from a WireGuard config string.
    Returns a base64 encoded PNG image string safe to embed in HTML.
    """
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_L,
        box_size=6,
        border=4,
    )
    qr.add_data(config_text)
    qr.make(fit=True)

    img = qr.make_image(fill_color='black', back_color='white')

    buffer = io.BytesIO()
    img.save(buffer, format='PNG')
    buffer.seek(0)

    encoded = base64.b64encode(buffer.getvalue()).decode('utf-8')
    return f'data:image/png;base64,{encoded}'
