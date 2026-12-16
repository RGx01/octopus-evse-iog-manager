# Security

## Reporting a vulnerability

Please **don't open a public issue** for a security problem. Report it privately:
**[Security → Report a vulnerability](https://github.com/RGx01/octopus-evse-iog-manager/security/advisories/new)**
on this repository. It is maintained by one person, so a reply may take a few days.

Only the latest release, and the latest beta while there is one, gets fixes.

## What the integration holds, and where

- **No credentials.** It makes no network calls of its own. It reads Home Assistant
  entities, and sets the charge target through the Octopus Energy integration, which
  holds your Octopus details.
- **Your settings** (vehicle names, battery sizes, which sensors to use) are in Home
  Assistant's own configuration storage.
- **Each vehicle's session** (its state, when it was plugged in, its last known SoC) is
  in Home Assistant's `.storage` folder, and so in its backups.
- **A vehicle's location** is read only as home, away or unknown. That is shown on its
  Session State sensor, which Home Assistant's history records like any other.

The log names your vehicles and their SoC. Check it before attaching it to an issue:
anyone can read it there.
