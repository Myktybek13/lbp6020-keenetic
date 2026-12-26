/*
 * On MIPS the pipe() system call returns both descriptors in registers. The musl
 * wrapper built by Zig 0.16 returns 3 instead of 0 on the KN-3810, so call the
 * pipe2 system call directly (musl's pipe2() without flags calls pipe() again).
 */
#define _GNU_SOURCE
#include <sys/syscall.h>
#include <unistd.h>

int pipe(int fd[2])
{
	return (int)syscall(SYS_pipe2, fd, 0);
}
