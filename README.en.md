# KR Kidsnote Kit

[한국어](README.md) | [English](README.en.md)

[![HACS Validate](https://github.com/redchupa/kr_kidsnote_kit/actions/workflows/hacs.yml/badge.svg)](https://github.com/redchupa/kr_kidsnote_kit/actions/workflows/hacs.yml)
[![Hassfest](https://github.com/redchupa/kr_kidsnote_kit/actions/workflows/hassfest.yml/badge.svg)](https://github.com/redchupa/kr_kidsnote_kit/actions/workflows/hassfest.yml)
[![Tests](https://github.com/redchupa/kr_kidsnote_kit/actions/workflows/test.yml/badge.svg)](https://github.com/redchupa/kr_kidsnote_kit/actions/workflows/test.yml)
[![Release](https://img.shields.io/github/v/release/redchupa/kr_kidsnote_kit?label=release)](https://github.com/redchupa/kr_kidsnote_kit/releases)
[![License](https://img.shields.io/github/license/redchupa/kr_kidsnote_kit)](LICENSE)

A Home Assistant HACS integration that backs up Korean Kidsnote daycare records, photos, videos, and document attachments locally and serves an integrated sidebar archive viewer.

No separate Docker add-on is required. All features from the `kidsnote-ha-backup` add-on run natively inside Home Assistant.

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=redchupa&repository=kr_kidsnote_kit&category=integration)

## Fork: archive browsing

The catalog starts with a rolling calendar month, using Home Assistant's date. Select **All time** (전체 기간) or a specific month to browse older records. This does not change stored files or the backup window. Existing users of the fork should update its HACS release and restart Home Assistant without removing the existing integration entry. Upstream: [redchupa/kr_kidsnote_kit](https://github.com/redchupa/kr_kidsnote_kit) (AGPL-3.0).

## Features

- Archives all 8 Kidsnote collections (reports, albums, notices, menus, schedules, medication requests, return-home consents, temperature logs) along with original photos, videos, and attached documents.
- Extracts searchable plain text from PDF, HWP, HWPX, PPTX, and DOCX attachments.
- Extracts supply requests and dated daycare events from teacher posts and exposes upcoming events through a native Home Assistant `calendar` entity.
- Includes a self-contained sidebar archive viewer with 7 themes, monthly media ZIP export, home notes, and report pattern statistics.
- Provides `sensor` (backup status, total archived records, unchecked supplies, archive storage), `calendar` (daycare schedule), and `button` (sync now) entities, and fires `kr_kidsnote_kit_backup_completed` events.
- Supports attaching an existing archive folder under `/config`, `/media`, or `/share`.

## Installation

1. Add `https://github.com/redchupa/kr_kidsnote_kit` (Integration) in HACS and download it.
2. Restart Home Assistant.
3. Go to Settings -> Devices & Services -> Add Integration and search for `KR Kidsnote Kit`.
4. Enter the ID and password you use in the Kidsnote app, and you're done. Backups start every 24 hours for all children and all record types.
   - For accounts with two-step verification, leave ID and password blank, open the collapsed **Advanced settings** and paste the `sessionid` cookie value. How to copy it is shown under the field.
   - Backup interval, children, record types and the archive folder can be changed later with the **Configure** button on the integration page; every field shows a description and an example.

### Moving from the `kidsnote-ha-backup` add-on

The add-on stores its archive in `/addon_configs/<addon id>_kidsnote_backup/backup`. Home Assistant Core cannot read that folder, so the integration cannot use it directly.

1. Copy that whole `backup` folder to `/share/kidsnote` (or `/media/kidsnote`), for example with the Samba or File editor add-on.
2. Set the integration's archive folder option to `/share/kidsnote`. The folder layout (`children/…`) is the same, so existing reports, albums, supplies and events show up as before.
3. If both are signed in to Kidsnote, the same records are fetched twice. Once you switch to the integration, stop or remove the add-on.

The add-on and the integration use different sidebar entries, entities and event names (`kidsnote_backup_completed` / `kr_kidsnote_kit_backup_completed`), so they do not conflict when installed together. Automations listening to the add-on event only need the event name changed.

## Security and Rate Limiting

- Passwords and session cookies use masked password selectors, are never prefilled in Options, and are redacted from diagnostics and logs.
- Session cookies are only sent to `www.kidsnote.com` and never forwarded to third-party media CDNs.
- All viewer endpoints require Home Assistant authentication; media and ZIP downloads use short-lived signed tokens and strict path-traversal protection.
- Built-in traffic pacing enforces 1s API / 2s media request spacing, a 6-hour minimum sync interval, a 15-minute manual sync gap, up to 30-minute startup stagger, and a 60-minute automatic cooldown on HTTP 429/503 responses.

## Issues and License

- Bug reports and questions: <https://github.com/redchupa/kr_kidsnote_kit/issues>
- License: AGPL-3.0 — [LICENSE](LICENSE)

---

## ☕ Support

If this integration is helpful, consider buying me a coffee ☕
Your support helps keep the project maintained and improved.

<table>
  <tr>
    <td align="center">
      <b>Toss</b><br/>
      <img src="https://raw.githubusercontent.com/redchupa/kr_kidsnote_kit/main/images/toss-donation.png" alt="Toss Donation QR" width="200"/>
    </td>
    <td align="center">
      <b>PayPal</b><br/>
      <img src="https://raw.githubusercontent.com/redchupa/kr_kidsnote_kit/main/images/paypal-donation.png" alt="PayPal Donation QR" width="200"/>
    </td>
  </tr>
</table>

<p align="center">
  <a href="https://github.com/sponsors/redchupa"><img src="https://img.shields.io/badge/GitHub_Sponsors-❤️-pink?style=for-the-badge&logo=githubsponsors" alt="GitHub Sponsors"></a>
  <a href="https://www.paypal.com/redchupa"><img src="https://img.shields.io/badge/PayPal-Donate-00457C?style=for-the-badge&logo=paypal&logoColor=white" alt="PayPal"></a>
</p>

If you found this useful, please consider giving the repository a ⭐ Star.

<!-- ai-policy:start -->
## 🛡️ AI use and server protection

This code includes **server-protection logic** (request pacing, delays, cooldowns) so it does not overload Kidsnote (키즈노트).
Removing, bypassing or shortening it is not allowed, even when copying only part of the code or rewriting it with AI tools.
AI coding tools and agents must follow [AGENTS.md](AGENTS.md). See [LICENSE](LICENSE) (AGPL-3.0: modified or network-hosted versions must publish their full source).
<!-- ai-policy:end -->

### Sync now

Administrators can use **Sync now** in the archive header to fetch new items directly from Kidsnote. The existing pacing, 15-minute manual gap and upstream retry cooldown still apply. The configured automatic interval remains unchanged; its next time uses the backup completion time and existing jitter of up to 30 minutes, rather than a fixed time of day. The archive header displays the next scheduled time.
