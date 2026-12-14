Wattch testbed
==============

This partition (label WATTCH) is readable from any computer. Before booting:

1. Put your SSH public key in ssh/authorized_keys.
2. For Wi-Fi, set ssid and password in config.toml. Ethernet needs nothing.

Then boot the machine from this disk and log in:

    ssh wattch@wattch-testbed.local

wattch-powerd runs with the linux-rapl backend and the wattch user may read
it, for example:

    wattch sources
    wattch capture --duration-ms 5000 --out /data/runs

This partition is mounted at /data, so captures written there can be read
on another computer.

Docs: https://chakibbelgaid.com/wattch/docs/guides/testbed-image
