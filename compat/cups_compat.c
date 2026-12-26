/*
 * Minimal replacement for the libcups functions used by rastertocapt.
 * Copyright (C) 2026 Myktybek. Licensed under the GNU GPL version 3, like the driver it links with.
 *
 * Transport is the standard CUPS filter layout: fd 1 = data to printer,
 * fd 3 = back channel (data from printer), fd 4 = side channel.
 * Raster input: uncompressed CUPS raster v3 in host byte order ("RaS3").
 */
#include <errno.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <cups/cups.h>
#include <cups/raster.h>
#include <cups/sidechannel.h>

#define BACK_FD 3
#define SIDE_FD 4
#define RASTER_SYNC_V3 0x52615333u /* "RaS3" */

_Static_assert(sizeof(cups_page_header2_t) == 1796, "raster header layout");

static int64_t now_ms(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

/* 1 = readable (or EOF), 0 = timeout, -1 = error. Restarts after signals. */
static int wait_fd(int fd, int64_t deadline)
{
	for (;;) {
		int64_t left = deadline - now_ms();
		struct pollfd p = { .fd = fd, .events = POLLIN };
		int r = poll(&p, 1, left > 0 ? (int)left : 0);
		if (r > 0)
			return (p.revents & POLLNVAL) ? -1 : 1;
		if (r == 0)
			return 0;
		if (errno != EINTR)
			return -1;
	}
}

static int read_full(int fd, void *buf, size_t n, int64_t deadline)
{
	uint8_t *p = buf;
	while (n) {
		if (deadline >= 0 && wait_fd(fd, deadline) != 1)
			return -1;
		ssize_t r = read(fd, p, n);
		if (r < 0 && errno == EINTR)
			continue;
		if (r <= 0)
			return -1;
		p += r;
		n -= (size_t)r;
	}
	return 0;
}

static int write_full(int fd, const void *buf, size_t n)
{
	const uint8_t *p = buf;
	while (n) {
		ssize_t r = write(fd, p, n);
		if (r < 0 && errno == EINTR)
			continue;
		if (r <= 0)
			return -1;
		p += r;
		n -= (size_t)r;
	}
	return 0;
}

ssize_t cupsBackChannelRead(char *buffer, size_t bytes, double timeout)
{
	ssize_t r;
	if (wait_fd(BACK_FD, now_ms() + (int64_t)(timeout * 1000)) != 1)
		return -1;
	do
		r = read(BACK_FD, buffer, bytes);
	while (r < 0 && errno == EINTR);
	return r;
}

cups_sc_status_t cupsSideChannelDoRequest(cups_sc_command_t command,
		char *data, int *datalen, double timeout)
{
	int64_t deadline = now_ms() + (int64_t)(timeout * 1000);
	uint8_t h[4] = { (uint8_t)command, 0, 0, 0 };
	size_t len;

	if (write_full(SIDE_FD, h, sizeof(h)) || read_full(SIDE_FD, h, sizeof(h), deadline))
		return CUPS_SC_STATUS_TIMEOUT;
	len = ((size_t)h[2] << 8) | h[3];
	if (h[0] != (uint8_t)command)
		return CUPS_SC_STATUS_BAD_MESSAGE;
	if (len > (size_t)(datalen ? *datalen : 0) || (len && !data))
		return CUPS_SC_STATUS_TOO_BIG;
	if (len && read_full(SIDE_FD, data, len, deadline))
		return CUPS_SC_STATUS_TIMEOUT;
	if (datalen)
		*datalen = (int)len;
	return (cups_sc_status_t)h[1];
}

struct _cups_raster_s {
	int fd;
	uint64_t remaining; /* unread pixel bytes of the current page */
};

cups_raster_t *cupsRasterOpen(int fd, cups_mode_t mode)
{
	uint32_t sync = 0;
	cups_raster_t *r;
	if (mode != CUPS_RASTER_READ || read_full(fd, &sync, sizeof(sync), -1))
		return NULL;
	if (sync != RASTER_SYNC_V3) {
		fprintf(stderr, "ERROR: unsupported raster format 0x%08x\n", (unsigned)sync);
		return NULL;
	}
	r = calloc(1, sizeof(*r));
	if (r)
		r->fd = fd;
	return r;
}

unsigned cupsRasterReadHeader2(cups_raster_t *r, cups_page_header2_t *h)
{
	if (!r || r->remaining || read_full(r->fd, h, sizeof(*h), -1))
		return 0;
	if (!h->cupsBytesPerLine || !h->cupsHeight || h->cupsBytesPerLine > 65536 ||
			h->cupsHeight > 65535 || h->cupsColorOrder != CUPS_ORDER_CHUNKED) {
		fprintf(stderr, "ERROR: invalid raster page header\n");
		return 0;
	}
	r->remaining = (uint64_t)h->cupsBytesPerLine * h->cupsHeight;
	return 1;
}

unsigned cupsRasterReadPixels(cups_raster_t *r, unsigned char *p, unsigned len)
{
	if (!r || len > r->remaining || read_full(r->fd, p, len, -1))
		return 0;
	r->remaining -= len;
	return len;
}

void cupsRasterClose(cups_raster_t *r)
{
	free(r);
}

int cupsParseOptions(const char *arg, int num, cups_option_t **options)
{
	char *copy = strdup(arg ? arg : ""), *save = NULL, *t;
	if (!copy)
		return num;
	for (t = strtok_r(copy, " ", &save); t; t = strtok_r(NULL, " ", &save)) {
		char *eq = strchr(t, '=');
		cups_option_t *n;
		if (!eq || eq == t)
			continue;
		*eq = '\0';
		n = realloc(*options, (size_t)(num + 1) * sizeof(*n));
		if (!n)
			break;
		*options = n;
		n[num].name = strdup(t);
		n[num].value = strdup(eq + 1);
		num++;
	}
	free(copy);
	return num;
}

const char *cupsGetOption(const char *name, int num, cups_option_t *options)
{
	for (int i = 0; i < num; i++)
		if (options[i].name && !strcmp(options[i].name, name))
			return options[i].value;
	return NULL;
}

void cupsFreeOptions(int num, cups_option_t *options)
{
	for (int i = 0; i < num; i++) {
		free(options[i].name);
		free(options[i].value);
	}
	free(options);
}
