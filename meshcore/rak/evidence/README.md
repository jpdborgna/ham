# Evidence

Raw output from the hardware tests, one file per test (IDs match [`../TESTS.md`](../TESTS.md)).
192.168.0.40 stands for the device's private LAN address. The private key is never recorded.

How they were run (2026-11-27): Claude Code ran the telnet, WebSocket, USB serial and upload
commands from the tester's PC and saved the output here; the tester handled the hardware
(reset presses, the Ethernet cable), the browser config tool and the phone. Lines marked
"reported by user" (the tester) are what the tester saw on screen, not captured output.

P1, P2: the first two MeshCore pull requests on their own. H22–H35: the final code.
H13a is the only first-round result kept (2026-11-25, first version of the code); every other
first-round test was repeated on the final code and its old result removed.

The Bluetooth MAC address in `H32-ble-ota.txt` is partly redacted.
