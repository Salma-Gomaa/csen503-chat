"""
netinfo.py — Network / link-layer helper: find the laptop's IP address on the
local Wi-Fi so the phones know where to connect, and print it as a QR code.
Owner: Salma (server core & networking)

How devices "discover" the server in our design
  * All devices join the SAME Wi-Fi (we use a phone hotspot -> no client
    isolation, unlike many university networks).
  * The hotspot's DHCP server gives every device a private IPv4 address
    (e.g. 192.168.43.x or 172.20.10.x).
  * The server prints its own address + a QR code; phones scan it and the
    browser connects to http://<laptop-ip>:8080 .
"""
import socket


def lan_ip_addresses() -> list[str]:
    """Best guesses for this machine's IPv4 addresses on the local network."""
    found = []
    # Trick: "connect" a UDP socket towards a public IP. No packet is sent,
    # but the OS picks the outgoing interface -> we read its local address.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    # Fallback: every address bound to this computer's name.
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip not in found:
                found.append(ip)
    except OSError:
        pass
    found = [ip for ip in found if not ip.startswith("127.")]
    return found or ["127.0.0.1"]


def print_banner(port: int):
    ips = lan_ip_addresses()
    url = f"http://{ips[0]}:{port}"
    line = "=" * 60
    print(line)
    print(" Real-Time Chat server is running")
    print(f" Phones: open  {url}")
    for ip in ips[1:]:
        print(f"   (other address of this laptop: http://{ip}:{port})")
    print(f" Live statistics:  {url}/stats")
    print(" Press Ctrl+C to stop.")
    print(line)
    try:
        import qrcode                     # optional: pip install qrcode
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.print_ascii(invert=True)
        print(" ^ scan this with the phone camera")
    except ImportError:
        print(" (install 'qrcode' to also show a QR code here)")
    except Exception:
        pass
    print(line, flush=True)
