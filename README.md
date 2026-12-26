# Canon LBP6020 as a network printer on a Keenetic router

Turns a USB-only **Canon i-SENSYS LBP6020** into an ordinary network printer (AirPrint / IPP).
The router does all the work: phones and computers need no Canon driver and no extra app.

- **No stops between sheets.** 3 pages took 92 s with the original driver settings and 22 s now.
- **Survives real life.** Retries a failed paper pickup, waits for paper, resumes after the printer is switched off.
- **Queue.** Jobs from several devices are printed one after another, and a job can be cancelled.
- **Small.** About 1.1 MB on the router; jobs and logs stay in RAM.

## What has been tested

| | Status |
|---|---|
| Printer | one Canon LBP6020 (USB 04a9:2771) |
| Router | one Keenetic KN-3810, KeeneticOS 5.2.2, Entware mipsel |
| Printing from iPhone, Android, macOS and Windows | works |
| Restart of the router | the service starts by itself |
| Empty tray, cancelling while pages are inside the printer | works |
| Paper running out in the middle of a long document, printer switched off during a job | simulator only |
| Other Keenetic models, other Canon printers | **not tested** |

The build is for little-endian MIPS (`mipsel`) Entware. ARM models need another compiler target.

## Security

There is no password and no encryption: any device on the home network can print, and print data travels unencrypted.
**Never forward port 631 to the internet.**

## Installation

You need a Keenetic with a USB port, the OPKG component and Entware (`mipsel`), SSH access with a key,
and a Mac or Linux computer with git, make and a C compiler. The build has been tested only on macOS (Apple silicon).

    cp router.conf.example router.conf   # set the router address and the key
    ./setup.sh                           # downloads sources and the compiler, once
    ./build.sh
    ./install.sh

Save the router's startup-config first. The installer writes only to `/opt/lib/lbp6020` and
`/opt/etc/init.d/S80lbp6020`; KeeneticOS settings are not changed. If a new version does not start,
the previous one is restored. `./uninstall.sh` removes everything.

Then choose **Canon LBP6020** in the print dialog. On a Mac, "Use" must say AirPrint.

## Troubleshooting

| What | Command |
|---|---|
| State of the service and the printer | `./kn /opt/etc/init.d/S80lbp6020 status` |
| Log | `./kn 'tail -50 /tmp/lbp6020/log'` |
| Restart (interrupts the current job) | `./kn /opt/etc/init.d/S80lbp6020 restart` |
| Ask the printer without printing, when idle | `./kn '/opt/lib/lbp6020/captprint --query'` |

"No paper" although there is paper: the sheet was not picked up six times in a row. Fix the paper and wait:
the program tries again about once a minute for up to 15 minutes.
Crooked or failed pickup usually means a dirty roller or loose paper guides.

## How it works

    phone → ippeveprinter (IPP server from CUPS, patched) → captprint → rastertocapt (CAPT driver, patched) → USB

- `src/captprint.c` checks the job, converts URF/PWG raster to 1-bit pages and resumes after failures.
- `patches/driver-paper.patch`: page queue, speed, paper pickup. `patches/ippeveprinter-queue.patch`: job queue, cancel.
- `router/lbp6020d` restarts the service after a crash, keeps the Bonjour entry and limits the log.
- The Bonjour entry is a service file for the avahi-daemon that is already part of KeeneticOS.

## Findings about the LBP6020

Useful for anyone working on a CAPT driver. Measured on one printer and compared with a USB recording of Canon's Windows driver.

1. **Byte 54 of the page header (`0xD0A0`).** The value `0x40` ("special print adjustment") makes the printer wait
   19 s before every sheet instead of 3.5 s. Canon's driver sent `0`.
2. **600×400 dpi.** The printer feeds sheets without stopping only with resolution byte `0x81` (600×400, 1 bit per dot).
   At 600×600 it stops after every sheet, with 1 or 2 bits per dot. So single sheets are printed at 600×600 here,
   longer jobs at 600×400.
3. **Order of margins.** Bytes 22–23 are the left margin, 24–25 the top one.
4. **Queueing.** Send the next page at once, but send `StartPrint` (`0xE0A7`) only when the printer has started decoding
   that page. One `StartPrint` for several pages was ignored.
5. **Failed pickup** looks like "no paper", and the state stays even after the tray is reloaded. After `ClearMisPrint`
   the paper signal comes back in about 10 s.

About 4.5 s pass between sheets; Canon's driver needed about 3 s. The reason for the rest is unknown.

## Tests

    python3 tests/e2e.py basic 8701   # one scenario
    zsh tests/all.sh                  # all of them, about a minute

They run the whole path against a printer simulator that turns the received data back into pages and compares every dot.

## Licence and support

GPL-3.0, see [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md). Built on
[captdriver-lbp6020](https://github.com/pavelmaksimov/captdriver-lbp6020) and [CUPS](https://github.com/OpenPrinting/cups).
Provided as is, without warranty or promised support.
