/*
 * captprint - prints one URF/PWG raster job on a Canon CAPT printer.
 * Copyright (C) 2026 Myktybek. Licensed under the GNU GPL version 3.
 *
 * Run by ippeveprinter as: captprint <job-file>. Environment:
 *   CAPT_DEVICE  /dev/usb/lp0 (default); for tests a unix socket or sim:<port>
 *   CAPT_SIM_ID  IEEE 1284 device ID, used only with a simulator socket
 *   CAPT_DRIVER  path of rastertocapt
 *   CAPT_VRES    vertical resolution, 400 or 600; by default 400 for jobs of several sheets
 *                (the printer feeds them without stopping) and 600 for a single sheet
 *   CAPT_ONCE    if set, stop at the first failure instead of retrying
 *   IPP_COPIES   number of copies (set by ippeveprinter)
 *
 * Process layout: converter -> (CUPS raster) -> rastertocapt <-> this process <-> USB.
 */
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <cups/raster.h>

#ifdef __linux__
#define LPIOC_GET_DEVICE_ID(len) _IOC(_IOC_READ, 'P', 1, len)
#define LPIOC_SOFT_RESET _IOC(_IOC_NONE, 'P', 7, 0)
#endif

#define MARGIN 118           /* unprintable border, 600 dpi pixels */
#define MAX_PAGES 2000
#define MAX_LINE (15000u * 3u)
#define RETRY_SECONDS 900    /* how long to wait for the user to fix the printer */
#define USB_STALL_SECONDS 90

static volatile sig_atomic_t cancelled;
static void on_term(int s) { (void)s; cancelled = 1; }

static int64_t now_ms(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

/* ---------- input: URF and PWG raster ---------- */

struct page { unsigned width, height, dpi, bypp; int black_is_high; };

static unsigned vres = 600;  /* vertical output resolution */
static FILE *in;
static int is_urf;

static uint32_t be32(const uint8_t *p)
{
	return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

static int open_job(const char *path)
{
	uint8_t h[12];
	if (in)
		fclose(in);
	in = fopen(path, "rb");
	if (!in || fread(h, 1, 4, in) != 4)
		return -1;
	if (!memcmp(h, "RaS2", 4)) {
		is_urf = 0;
		return 0;
	}
	if (fread(h + 4, 1, 8, in) != 8 || memcmp(h, "UNIRAST", 8))
		return -1;
	is_urf = 1;
	return 0;
}

/* 1 = page, 0 = end of job, -1 = damaged or unsupported */
static int read_page_header(struct page *pg)
{
	uint8_t h[1796];
	size_t want = is_urf ? 32 : sizeof(h), got = fread(h, 1, want, in);
	unsigned bpp, cs;

	if (got == 0)
		return 0;
	if (got != want)
		return -1;
	if (is_urf) {
		bpp = h[0];
		cs = h[1];
		pg->width = be32(h + 12);
		pg->height = be32(h + 16);
		pg->dpi = be32(h + 20);
		pg->black_is_high = 0;
		if (!((bpp == 8 && (cs == 0 || cs == 4)) || (bpp == 24 && (cs == 1 || cs == 5))))
			return -1;
	} else {
		pg->dpi = be32(h + 276);
		pg->width = be32(h + 372);
		pg->height = be32(h + 376);
		bpp = be32(h + 388);
		cs = be32(h + 400);
		pg->black_is_high = cs == 3;
		if (!((bpp == 8 && (cs == 0 || cs == 3 || cs == 18)) || (bpp == 24 && (cs == 1 || cs == 19 || cs == 20))))
			return -1;
		if (be32(h + 392) != pg->width * (bpp / 8))
			return -1;
	}
	pg->bypp = bpp / 8;
	if (pg->dpi < 72 || pg->dpi > 1200 || !pg->width || !pg->height ||
			pg->width > MAX_LINE / 3 || pg->height > 30000)
		return -1;
	return 1;
}

/* Decode one PackBits-like line; *repeat = how many more times it is used. */
static int read_line(const struct page *pg, uint8_t *line, unsigned *repeat)
{
	unsigned pos = 0, size = pg->width * pg->bypp, n;
	int c = getc(in);
	if (c == EOF)
		return -1;
	*repeat = (unsigned)c;
	while (pos < size) {
		if ((c = getc(in)) == EOF)
			return -1;
		if (is_urf && c == 128) {
			memset(line + pos, 0xFF, size - pos);
			break;
		}
		if (c < 128) {
			n = ((unsigned)c + 1) * pg->bypp;
			if (n > size - pos || fread(line + pos, 1, pg->bypp, in) != pg->bypp)
				return -1;
			for (unsigned i = pg->bypp; i < n; i++)
				line[pos + i] = line[pos + i - pg->bypp];
		} else {
			n = (257u - (unsigned)c) * pg->bypp;
			if (n > size - pos || fread(line + pos, 1, n, in) != n)
				return -1;
		}
		pos += n;
	}
	return 0;
}

/* ---------- output raster ---------- */

static const struct { const char *name; unsigned w, h; } papers[] = {
	{ "A4", 4960, 7014 }, { "A5", 3496, 4960 }, { "B5", 4298, 6070 },
	{ "Executive", 4350, 6300 }, { "Legal", 5100, 8400 }, { "Letter", 5100, 6600 },
};

/* 45 degree clustered-dot screen, about 106 lpi at 600 dpi */
static const uint8_t screen[8][8] = {
	{ 24, 10, 12, 26, 35, 47, 49, 37 }, {  8,  0,  2, 14, 45, 59, 61, 51 },
	{ 22,  6,  4, 16, 43, 57, 63, 53 }, { 30, 20, 18, 28, 33, 41, 55, 39 },
	{ 34, 46, 48, 36, 25, 11, 13, 27 }, { 44, 58, 60, 50,  9,  1,  3, 15 },
	{ 42, 56, 62, 52, 23,  7,  5, 17 }, { 32, 40, 54, 38, 31, 21, 19, 29 },
};

static unsigned absdiff(unsigned a, unsigned b) { return a > b ? a - b : b - a; }

static int convert_page(const struct page *pg, int out)
{
	static uint8_t line[MAX_LINE], row[1024], tone[8192];
	static uint8_t ink[256];
	static unsigned srcx[8192];
	cups_page_header2_t h;
	unsigned w600 = (unsigned)((uint64_t)pg->width * 600 / pg->dpi);
	unsigned h600 = (unsigned)((uint64_t)pg->height * 600 / pg->dpi);
	unsigned best = 0, bestd = ~0u, repeat = 0, have = 0, aw, ah, bpl;
	unsigned top = vres == 400 ? 117 : MARGIN; /* 78 lines of 400 dpi, as in Canon's driver */
	int xoff, yoff;

	for (unsigned i = 0; i < sizeof(papers) / sizeof(papers[0]); i++) {
		unsigned d = absdiff(papers[i].w, w600) + absdiff(papers[i].h, h600);
		if (d < bestd) {
			bestd = d;
			best = i;
		}
	}
	/* Same paper: keep the top-left corner. Different paper: centre the image. */
	xoff = bestd <= 60 ? 0 : ((int)papers[best].w - (int)w600) / 2;
	yoff = bestd <= 60 ? 0 : ((int)papers[best].h - (int)h600) / 2;
	if (!ink[0])
		for (int i = 0; i < 256; i++)
			ink[i] = (uint8_t)lrint(255.0 - 255.0 * pow(i / 255.0, 1.4));

	aw = papers[best].w - 2 * MARGIN;
	ah = vres == 400 ? ((papers[best].h * 2 / 3) & ~1u) - 2 * 78 : papers[best].h - 2 * MARGIN;
	bpl = ((aw + 15) / 16) * 2;

	memset(&h, 0, sizeof(h));
	h.HWResolution[0] = 600;
	h.HWResolution[1] = vres;
	h.cupsWidth = bpl * 8;
	h.cupsHeight = ah;
	h.cupsBitsPerColor = h.cupsBitsPerPixel = 1;
	h.cupsBytesPerLine = bpl;
	h.cupsColorSpace = CUPS_CSPACE_K;
	h.cupsNumColors = 1;
	h.cupsRowCount = 70;
	h.cupsPageSize[0] = papers[best].w * 72.0f / 600.0f;
	h.cupsPageSize[1] = papers[best].h * 72.0f / 600.0f;
	h.cupsImagingBBox[0] = MARGIN * 72.0f / 600.0f;
	h.cupsImagingBBox[1] = (float)top * 72.0f / 600.0f;
	h.cupsImagingBBox[2] = h.cupsPageSize[0] - h.cupsImagingBBox[0];
	h.cupsImagingBBox[3] = h.cupsPageSize[1] - h.cupsImagingBBox[1];
	h.cupsInteger[1] = 7; /* driver default toner density */
	snprintf(h.cupsPageSizeName, sizeof(h.cupsPageSizeName), "%s", papers[best].name);
	if (out >= 0 && write(out, &h, sizeof(h)) != (ssize_t)sizeof(h))
		return -1;

	for (unsigned x = 0; x < aw; x++) {
		int sx = (int)x + MARGIN - xoff;
		srcx[x] = sx < 0 || (unsigned)sx >= w600 ? ~0u : (unsigned)((uint64_t)sx * pg->dpi / 600);
	}
	/* 'have' counts source lines consumed; line[] holds source line have-1 */
	for (unsigned y = 0; y < ah; y++) {
		/* 400 dpi: three 600 dpi lines become two; the darker of the merged pair is kept,
		 * so that thin lines never disappear. */
		int merged = vres == 400 && (y & 1);
		int first = vres == 400 ? (int)(y / 2 * 3 + (y & 1)) : (int)y;
		memset(row, 0, bpl);
		memset(tone, 255, aw);
		for (int sy = first + (int)top - yoff, last = sy + merged; sy <= last; sy++) {
			unsigned want;
			if (sy < 0 || (unsigned)sy >= h600)
				continue;
			want = (unsigned)((uint64_t)(unsigned)sy * pg->dpi / 600);
			while (have <= want) {
				if (repeat)
					repeat--;
				else if (read_line(pg, line, &repeat))
					return -1;
				have++;
			}
			for (unsigned x = 0; out >= 0 && x < aw; x++) {
				unsigned g, sx = srcx[x];
				const uint8_t *p;
				if (sx >= pg->width)
					continue;
				p = line + (size_t)sx * pg->bypp;
				g = pg->bypp == 3 ? (77u * p[0] + 150u * p[1] + 29u * p[2]) >> 8 : p[0];
				if (pg->black_is_high)
					g = 255 - g;
				if (g < tone[x])
					tone[x] = (uint8_t)g;
			}
		}
		for (unsigned x = 0; out >= 0 && x < aw; x++)
			if (ink[tone[x]] > 4u * screen[y & 7][x & 7] + 2u)
				row[x >> 3] |= (uint8_t)(0x80 >> (x & 7));
		if (out >= 0) {
			size_t off = 0;
			while (off < bpl) {
				ssize_t r = write(out, row + off, bpl - off);
				if (r < 0 && errno == EINTR)
					continue;
				if (r <= 0)
					return -1;
				off += (size_t)r;
			}
		}
	}
	while (have < pg->height) {
		if (repeat)
			repeat--;
		else if (read_line(pg, line, &repeat))
			return -1;
		have++;
	}
	return 0;
}

/* Count pages and verify the whole file before anything reaches the printer. */
static int check_job(const char *path)
{
	struct page pg;
	int n = 0, r;
	if (open_job(path))
		return -1;
	while ((r = read_page_header(&pg)) == 1)
		if (convert_page(&pg, -1) || ++n > MAX_PAGES)
			return -1;
	return r < 0 ? -1 : n;
}

/* Child: write pages first..pages*copies-1 (0-based) as CUPS raster v3. */
static void run_converter(const char *path, int pages, int copies, int first, int out)
{
	uint32_t sync = 0x52615333u;
	struct page pg;
	if (write(out, &sync, 4) != 4)
		_exit(1);
	for (int c = first / pages; c < copies; c++) {
		if (open_job(path))
			_exit(1);
		for (int i = 0; i < pages; i++) {
			int skip = c * pages + i < first;
			if (read_page_header(&pg) != 1 || convert_page(&pg, skip ? -1 : out))
				_exit(1);
		}
	}
	_exit(0);
}

/* ---------- printer device ---------- */

static int dev = -1, dev_is_sim;

static int open_device(const char *path)
{
	struct stat st;
	if (!strncmp(path, "sim:", 4)) { /* simulator on a local TCP port */
		struct sockaddr_in a = { .sin_family = AF_INET };
		a.sin_port = htons((uint16_t)atoi(path + 4));
		a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
		dev_is_sim = 1;
		dev = socket(AF_INET, SOCK_STREAM, 0);
		if (dev >= 0 && connect(dev, (struct sockaddr *)&a, sizeof(a))) {
			close(dev);
			dev = -1;
		}
		if (dev < 0)
			return -1;
		fcntl(dev, F_SETFL, O_NONBLOCK);
		fcntl(dev, F_SETFD, FD_CLOEXEC);
		return 0;
	}
	if (stat(path, &st))
		return -1;
	dev_is_sim = S_ISSOCK(st.st_mode);
	if (dev_is_sim) {
		struct sockaddr_un a = { .sun_family = AF_UNIX };
		snprintf(a.sun_path, sizeof(a.sun_path), "%s", path);
		dev = socket(AF_UNIX, SOCK_STREAM, 0);
		if (dev >= 0 && connect(dev, (struct sockaddr *)&a, sizeof(a))) {
			close(dev);
			dev = -1;
		}
		if (dev >= 0)
			fcntl(dev, F_SETFL, O_NONBLOCK);
	} else if (S_ISCHR(st.st_mode)) {
		/* KeeneticOS nprint opens the printer for a moment now and then */
		for (int i = 0; i < 50 && !cancelled; i++) {
			dev = open(path, O_RDWR | O_NONBLOCK);
			if (dev >= 0 || errno != EBUSY)
				break;
			usleep(100000);
		}
	} else {
		errno = ENOTTY;
	}
	if (dev >= 0)
		fcntl(dev, F_SETFD, FD_CLOEXEC);
	return dev < 0 ? -1 : 0;
}

static int device_id(char *buf, size_t size)
{
	if (dev_is_sim) {
		const char *id = getenv("CAPT_SIM_ID");
		snprintf(buf, size, "%s", id ? id : "MFG:Canon;MDL:LBP6020;CMD:CAPT;");
		return (int)strlen(buf);
	}
#ifdef __linux__
	{
		uint8_t raw[1024] = { 0 };
		size_t len;
		if (ioctl(dev, LPIOC_GET_DEVICE_ID(sizeof(raw)), raw) < 0)
			return -1;
		/* The length should include its own two bytes; the LBP6020 leaves them out. */
		len = (size_t)raw[0] << 8 | raw[1];
		if (len < 3 || len > sizeof(raw) - 3)
			return -1;
		snprintf(buf, size, "%s", (const char *)raw + 2);
		if (strlen(buf) > len)
			buf[len] = '\0';
		return (int)strlen(buf);
	}
#else
	return -1;
#endif
}

static void handle_side(int fd)
{
	uint8_t h[4], out[1100];
	char id[1024];
	int n = 0;
	if (recv(fd, h, 4, MSG_WAITALL) != 4)
		return;
	h[1] = 1;
	if (h[0] == 4) { /* GET_DEVICE_ID */
		n = device_id(id, sizeof(id));
		if (n < 0) {
			h[1] = 2; /* IO_ERROR */
			n = 0;
		}
	} else if (h[0] == 1) { /* SOFT_RESET */
#ifdef __linux__
		if (!dev_is_sim)
			ioctl(dev, LPIOC_SOFT_RESET, 0);
#endif
	} else {
		h[1] = 6; /* NOT_IMPLEMENTED */
	}
	out[0] = h[0];
	out[1] = h[1];
	out[2] = (uint8_t)(n >> 8);
	out[3] = (uint8_t)n;
	memcpy(out + 4, id, (size_t)n);
	(void)!write(fd, out, (size_t)n + 4);
}

/* ---------- one driver run ---------- */

static int cur_page;          /* first page that has not left the printer, 1-based within this run */
static char reason[32];       /* active printer-state-reasons keyword */

static void set_reason(const char *r)
{
	if (strcmp(reason, r)) {
		if (*reason)
			fprintf(stderr, "STATE: -%s\n", reason);
		if (*r)
			fprintf(stderr, "STATE: +%s-error\n", r);
		snprintf(reason, sizeof(reason), "%s", r);
	}
}

static void driver_line(const char *l)
{
	const char *p = strstr(l, "rastertocapt: page shipped ");
	if (p) {
		cur_page = atoi(p + 27) + 1;
	} else if (strstr(l, "rastertocapt: start page ")) {
		set_reason("");
	} else if (strstr(l, "CAPT: waiting for paper") || strstr(l, "[NO_PAPER]")) {
		set_reason("media-empty");
	} else if (strstr(l, "[DOOR_OPEN]")) {
		set_reason("cover-open");
	} else if (strstr(l, "[PAPER_JAM]")) {
		set_reason("media-jam");
	} else if (strstr(l, "[NO_CARTRIDGE]")) {
		set_reason("marker-supply-empty");
	} else if ((p = strstr(l, "engine error Eng=0x"))) {
		unsigned eng = (unsigned)strtoul(p + 19, NULL, 16);
		set_reason(eng & 0x4000 ? "cover-open" :
			eng & 0x0100 ? "media-jam" : "marker-supply-empty");
	}
	/* The driver logs routine milestones as warnings; keep them out of job-state-message. */
	fprintf(stderr, "%s%s\n", strncmp(l, "ERROR:", 6) && strncmp(l, "DEBUG:", 6) ? "INFO: " : "", l);
}

/* 0 = printed, 1 = failed, may be retried, 2+ = give up, -1 = device lost */
static int run_driver(const char *path, int pages, int copies, int first)
{
	int ras[2], data[2], back[2], err[2], side[2], status = 0, lost = 0, data_open = 1, err_open = 1;
	pid_t conv, drv;
	static uint8_t out[8192], inb[4096];
	size_t olen = 0, opos = 0, ilen = 0, ipos = 0, llen = 0;
	char lbuf[1024];
	int64_t progress = now_ms(), start = now_ms();
	int termed = 0, exited = 0;

	cur_page = 0;
	if (pipe(ras) || pipe(data) || pipe(back) || pipe(err) || socketpair(AF_UNIX, SOCK_STREAM, 0, side))
		return 1;
	if ((conv = fork()) == 0) {
		signal(SIGPIPE, SIG_DFL);
		signal(SIGTERM, SIG_DFL);
		close(ras[0]); close(data[0]); close(data[1]); close(back[0]); close(back[1]);
		close(err[0]); close(err[1]); close(side[0]); close(side[1]);
		run_converter(path, pages, copies, first, ras[1]);
	}
	if ((drv = fork()) == 0) {
		const char *bin = getenv("CAPT_DRIVER");
		int fds[5] = { ras[0], data[1], err[1], back[0], side[1] };
		if (!bin)
			bin = "/opt/lib/lbp6020/rastertocapt";
		for (int i = 0; i < 5; i++) /* move out of the way of 0..4 first */
			fds[i] = fcntl(fds[i], F_DUPFD, 32);
		for (int i = 0; i < 5; i++)
			dup2(fds[i], i);
		for (int i = 5; i < 64; i++)
			close(i);
		execl(bin, "rastertocapt", "1", "ipp", "job", "1", "", (char *)NULL);
		dprintf(2, "ERROR: cannot run %s: %s\n", bin, strerror(errno));
		_exit(127);
	}
	close(ras[0]); close(ras[1]); close(data[1]); close(back[0]); close(err[1]); close(side[1]);
	fcntl(back[1], F_SETFL, O_NONBLOCK);

	while (!exited || data_open || err_open) {
		struct pollfd p[5] = {
			{ .fd = !lost && data_open && !olen ? data[0] : -1, .events = POLLIN },
			{ .fd = lost ? -1 : dev, .events = (short)((olen ? POLLOUT : 0) | (ilen ? 0 : POLLIN)) },
			{ .fd = ilen ? back[1] : -1, .events = POLLOUT },
			{ .fd = err_open ? err[0] : -1, .events = POLLIN },
			{ .fd = exited || lost ? -1 : side[0], .events = POLLIN },
		};
		ssize_t r;
		if (poll(p, 5, 200) < 0 && errno != EINTR)
			break;
		if (p[0].revents) {
			r = read(data[0], out, sizeof(out));
			if (r > 0) {
				olen = (size_t)r;
				opos = 0;
				progress = now_ms();
			} else if (r == 0) {
				data_open = 0;
			}
		}
		if (p[1].revents & (POLLERR | POLLHUP | POLLNVAL))
			lost = 1;
		if (!lost && olen && (p[1].revents & POLLOUT)) {
			r = write(dev, out + opos, olen - opos);
			if (r > 0) {
				opos += (size_t)r;
				progress = now_ms();
				if (opos == olen)
					olen = 0;
			} else if (r < 0 && errno != EAGAIN && errno != EINTR) {
				lost = 1;
			}
		}
		if (!lost && !ilen && (p[1].revents & POLLIN)) {
			r = read(dev, inb, sizeof(inb));
			if (r > 0) {
				ilen = (size_t)r;
				ipos = 0;
				progress = now_ms();
			} else if (r == 0) {
				if (dev_is_sim)
					lost = 1;
				else
					usleep(10000); /* empty USB packet */
			} else if (errno != EAGAIN && errno != EINTR) {
				lost = 1;
			}
		}
		if (ilen && (p[2].revents & POLLOUT)) {
			r = write(back[1], inb + ipos, ilen - ipos);
			if (r > 0) {
				ipos += (size_t)r;
				if (ipos == ilen)
					ilen = 0;
			}
		}
		if (p[2].revents & (POLLERR | POLLHUP))
			ilen = 0;
		if (p[3].revents) {
			char c[512];
			r = read(err[0], c, sizeof(c));
			if (r <= 0)
				err_open = 0;
			for (ssize_t i = 0; i < r; i++) {
				if (c[i] == '\n' || llen == sizeof(lbuf) - 1) {
					lbuf[llen] = '\0';
					if (llen)
						driver_line(lbuf);
					llen = 0;
				}
				if (c[i] != '\n')
					lbuf[llen++] = c[i];
			}
		}
		if (p[4].revents & POLLIN)
			handle_side(side[0]);
		if (!exited && waitpid(drv, &status, WNOHANG) == drv)
			exited = 1;
		if (lost)
			data_open = 0;
		if (!lost && olen && now_ms() - progress > USB_STALL_SECONDS * 1000) {
			fprintf(stderr, "ERROR: printer stopped accepting data\n");
			lost = 1;
		}
		if (lost && !exited)
			kill(drv, SIGKILL);
		if (!exited && !termed && (cancelled || now_ms() - start > 6 * 3600 * 1000LL)) {
			kill(drv, SIGTERM); /* the driver releases the printer cleanly */
			termed = 1;
			progress = now_ms();
			start = now_ms();
		}
		if (!exited && termed && now_ms() - start > 60000)
			kill(drv, SIGKILL);
	}
	close(data[0]); close(back[1]); close(err[0]); close(side[0]);
	kill(conv, SIGKILL);
	while (waitpid(conv, NULL, 0) < 0 && errno == EINTR)
		;
	if (lost)
		return -1;
	return WIFEXITED(status) && WEXITSTATUS(status) != 1 ? WEXITSTATUS(status) : 1;
}

/* captprint --status: read only the device ID, send nothing to the printer. */
static int show_id(const char *path)
{
	char id[1024];
	if (open_device(path)) {
		fprintf(stderr, "ERROR: cannot open %s: %s\n", path, strerror(errno));
		return 1;
	}
	if (device_id(id, sizeof(id)) < 0) {
		fprintf(stderr, "ERROR: cannot read device ID: %s\n", strerror(errno));
		return 1;
	}
	printf("%s\n", id);
	return 0;
}

/* Send one parameterless query and print the reply. */
static int query(unsigned cmd, uint8_t *buf, size_t size)
{
	uint8_t c[4] = { (uint8_t)cmd, (uint8_t)(cmd >> 8), 4, 0 };
	size_t got = 0, want = 4;
	int64_t end = now_ms() + 5000;
	if (write(dev, c, 4) != 4)
		return -1;
	while (got < want && now_ms() < end) {
		struct pollfd p = { .fd = dev, .events = POLLIN };
		ssize_t n;
		if (poll(&p, 1, 200) <= 0)
			continue;
		n = read(dev, buf + got, size - got);
		if (n < 0 && errno != EAGAIN)
			return -1;
		if (n <= 0) {
			usleep(10000);
			continue;
		}
		got += (size_t)n;
		if (got >= 4)
			want = (size_t)buf[2] | (size_t)buf[3] << 8;
		if (want > size)
			break;
	}
	printf("%04X:", cmd);
	for (size_t i = 0; i < got; i++)
		printf(" %02X", buf[i]);
	printf("\n");
	return got >= 4 && got == want && buf[0] == c[0] && buf[1] == c[1] ? (int)got : -1;
}

/* captprint --query: device ID, then the two read-only queries every job starts with. */
static int show_status(const char *path)
{
	uint8_t b[1024];
	char id[1024];
	const uint8_t *x = b + 4;
	int n;
	if (show_id(path) || device_id(id, sizeof(id)) < 0)
		return 1;
	if (!strstr(id, "MDL:LBP6020;") && !strstr(id, "MODEL:LBP6020;") &&
			!strstr(id, "MDL:LBP6020B;") && !strstr(id, "MODEL:LBP6020B;")) {
		fprintf(stderr, "ERROR: unexpected model, nothing was sent\n");
		return 1;
	}
	if (query(0xA1A1, b, sizeof(b)) < 0)
		return 1;
	n = query(0xA0A8, b, sizeof(b));
	if (n < 4 + 36)
		return 1;
	printf("basic=%04x buffers=%u aux=%02x flags=%02x paper=%02x engine=%04x pages=%u/%u/%u/%u job=%u\n",
		x[0] | x[1] << 8, x[4] & 15, x[8], x[9], x[10], x[12] | x[13] << 8, x[14] | x[15] << 8,
		x[16] | x[17] << 8, x[18] | x[19] << 8, x[20] | x[21] << 8, x[28] | x[29] << 8);
	return 0;
}

int main(int argc, char **argv)
{
	const char *path = getenv("CAPT_DEVICE"), *c = getenv("IPP_COPIES");
	struct sigaction sa;
	int pages, copies, done = 0;
	int64_t deadline = 0;

	if (!path)
		path = "/dev/usb/lp0";
	if (argc != 2) {
		fprintf(stderr, "Usage: %s job-file | --status | --query\n", argv[0]);
		return 1;
	}
	if (!strcmp(argv[1], "--status"))
		return show_id(path);
	if (!strcmp(argv[1], "--query"))
		return show_status(path);

	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_term;
	sigaction(SIGTERM, &sa, NULL);
	sigaction(SIGINT, &sa, NULL);
	signal(SIGPIPE, SIG_IGN);

	copies = c ? atoi(c) : 1;
	if (copies < 1 || copies > 99)
		copies = 1;
	pages = check_job(argv[1]);
	if (pages <= 0) {
		fprintf(stderr, "ERROR: damaged or unsupported print data\n");
		return 1;
	}
	fprintf(stderr, "INFO: %d page(s), %d copy(ies)\n", pages, copies);
	fprintf(stderr, "ATTR: job-impressions=%d\n", pages * copies);

	vres = getenv("CAPT_VRES") ? (atoi(getenv("CAPT_VRES")) == 400 ? 400 : 600) : pages * copies > 1 ? 400 : 600;

	while (!cancelled) {
		int r, had_error;
		if (open_device(path)) {
			r = -1;
		} else {
			r = run_driver(argv[1], pages, copies, done);
			close(dev);
			dev = -1;
		}
		if (r == 0) {
			set_reason("");
			fprintf(stderr, "ATTR: job-impressions-completed=%d\n", pages * copies);
			return 0;
		}
		if (cancelled)
			break;
		/* driver gave up (2) or could not be started (127); CAPT_ONCE = never retry */
		if (r > 1 || getenv("CAPT_ONCE"))
			return 1;
		/* Pages before cur_page have already left the printer: do not print them again. */
		if (cur_page > 1) {
			done += cur_page - 1;
			deadline = 0;
			fprintf(stderr, "ATTR: job-impressions-completed=%d\n", done);
			if (done >= pages * copies) { /* failed after the last sheet had come out */
				set_reason("");
				return 0;
			}
		}
		cur_page = 0;
		had_error = *reason != '\0';
		if (r < 0)
			set_reason("other");
		if (!deadline)
			deadline = now_ms() + RETRY_SECONDS * 1000LL;
		if (now_ms() > deadline) {
			fprintf(stderr, "ERROR: printer is not ready, giving up\n");
			return 1;
		}
		fprintf(stderr, "INFO: %s, retrying\n", r < 0 ? "printer is off or disconnected" :
			had_error ? reason : "printer error");
		for (int i = 0; i < 50 && !cancelled; i++)
			usleep(100000);
	}
	set_reason("");
	fprintf(stderr, "INFO: job cancelled\n");
	return 1;
}
