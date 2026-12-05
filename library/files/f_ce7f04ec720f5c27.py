#!/usr/bin/env python3
"""
NPS-LLM Port Scanner (TCP Only)
Generates a simple TCP port scanner for IPv4 addresses based on user specifications.
Note: UDP scanning is unreliable without service responses; this implementation focuses on reliable TCP scans.
"""

import socket
import sys
from typing import List, Tuple

def validate_ip(ip: str) -> bool:
    """Validate IPv4 address format."""
    parts = ip.split('.')
    if len(parts) != 4:
        return False
    for part in parts:
        if not part.isdigit() or int(part) < 0 or int(part) > 255:
            return False
    return True

def validate_port_range(start: int, end: int) -> bool:
    """Validate port range (1-65535)."""
    return 1 <= start <= 65535 and 1 <= end <= 65535 and start <= end

def scan_ports(target: str, start_port: int, end_port: int) -> List[int]:
    """Scan TCP ports in the specified range."""
    open_ports = []
    for port in range(start_port, end_port + 1):
        try:
            with socket.create_connection((target, port), timeout=0.5):
                open_ports.append(port)
        except (socket.timeout, ConnectionRefusedError):
            continue
        except Exception as e:
            # Skip non-critical errors (e.g., network unreachable)
            pass
    return open_ports

def main():
    """Main entry point for the port scanner."""
    target = "192.168.1.1"  # Default target - replace with user-specified IP
    start_port = 1          # Default range start - replace as needed
    end_port = 1024         # Default range end - replace as needed

    # Validate inputs (would be replaced by user input in real implementation)
    if not validate_ip(target):
        print(f"Error: Invalid IP address format '{target}'. Use IPv4 (e.g., 192.168.1.1).")
        sys.exit(1)
    
    if not validate_port_range(start_port, end_port):
        print("Error: Port range must be between 1-65535 and start <= end.")
        sys.exit(1)

    # Perform scan
    open_ports = scan_ports(target, start_port, end_port)
    
    # Output results
    if open_ports:
        print(f"\nOpen ports on {target}:")
        for port in sorted(open_ports):
            print(f"  - Port {port} (TCP)")
    else:
        print(f"No open ports found on {target} between {start_port}-{end_port}.")

if __name__ == "__main__":
    main()
