/*
 * Minimal standalone process spawner for benches/grep.
 *
 * Why C instead of Python fork():
 *   1. Linux wait4() ru_maxrss inherits the parent's RSS high-water mark across
 *      fork(), giving Python-spawned children a ~22-30 MiB RSS floor. This
 *      binary stays ~1-2 MiB so peak RSS reflects the searched binary.
 *   2. Drains child stdout through a real pipe in 1 MiB chunks (never
 *      /dev/null) and optionally pins the child and drainer to separate CPUs.
 *   3. On Linux with --pmu, collects up to 3 user-space hardware counters
 *      (cycles:u, instructions:u, branch_misses:u) via perf_event_open with
 *      inherit=1 and enable_on_exec=1, reporting time_enabled and time_running
 *      so callers can verify 100% residency (zero multiplexing).
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#ifdef __linux__
#include <linux/perf_event.h>
#include <sched.h>
#include <sys/syscall.h>
#endif

static uint64_t now_ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        return 0;
    }
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static int pin_self(int cpu) {
    if (cpu < 0) return 0;
#ifdef __linux__
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu, &set);
    return sched_setaffinity(0, sizeof(set), &set);
#else
    (void)cpu;
    return 0;
#endif
}

#ifdef __linux__
struct pmu_read {
    uint64_t value;
    uint64_t time_enabled;
    uint64_t time_running;
};

static int open_hw_counter(pid_t pid, uint64_t config) {
    struct perf_event_attr pe;
    memset(&pe, 0, sizeof(pe));
    pe.type = PERF_TYPE_HARDWARE;
    pe.size = sizeof(pe);
    pe.config = config;
    pe.disabled = 1;
    pe.inherit = 1;
    pe.enable_on_exec = 1;
    pe.exclude_kernel = 1;
    pe.exclude_hv = 1;
    pe.read_format = PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING;
    return (int)syscall(SYS_perf_event_open, &pe, pid, -1, -1, PERF_FLAG_FD_CLOEXEC);
}
#endif

static void usage(const char *prog) {
    fprintf(stderr, "usage: %s [--pin CPU] [--drain-pin CPU] [--pmu] [--stdout-file PATH] [--stderr-file PATH] -- CMD [ARGS...]\n", prog);
}

int main(int argc, char **argv) {
    int pin_cpu = -1;
    int drain_cpu = -1;
    int want_pmu = 0;
    const char *stdout_file = NULL;
    const char *stderr_file = NULL;
    int i = 1;

    while (i < argc) {
        if (strcmp(argv[i], "--") == 0) {
            i++;
            break;
        } else if (strcmp(argv[i], "--pin") == 0 && i + 1 < argc) {
            pin_cpu = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--drain-pin") == 0 && i + 1 < argc) {
            drain_cpu = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--pmu") == 0) {
            want_pmu = 1;
        } else if (strcmp(argv[i], "--stdout-file") == 0 && i + 1 < argc) {
            stdout_file = argv[++i];
        } else if (strcmp(argv[i], "--stderr-file") == 0 && i + 1 < argc) {
            stderr_file = argv[++i];
        } else {
            usage(argv[0]);
            return 2;
        }
        i++;
    }
    if (i >= argc) {
        usage(argv[0]);
        return 2;
    }
    char **cmd = &argv[i];

    int out_pipe[2] = {-1, -1};
    int sync_pipe[2] = {-1, -1};
    if (stdout_file == NULL) {
        if (pipe(out_pipe) != 0) {
            perror("pipe(out)");
            return 2;
        }
#if defined(__linux__) && defined(F_SETPIPE_SZ)
        (void)fcntl(out_pipe[1], F_SETPIPE_SZ, 1024 * 1024);
#endif
    }
    if (pipe(sync_pipe) != 0) {
        perror("pipe(sync)");
        return 2;
    }

    pid_t pid = fork();
    if (pid < 0) {
        perror("fork");
        return 2;
    }

    if (pid == 0) {
        /* Child: wait until parent attaches optional PMU counters and starts timer. */
        close(sync_pipe[1]);
        char go = 0;
        ssize_t n = read(sync_pipe[0], &go, 1);
        close(sync_pipe[0]);
        if (n < 0) _exit(125);

        if (pin_cpu >= 0 && pin_self(pin_cpu) != 0) {
            _exit(124);
        }

        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            dup2(devnull, STDIN_FILENO);
        }
        if (stdout_file != NULL) {
            int fd = open(stdout_file, O_WRONLY | O_CREAT | O_TRUNC, 0644);
            if (fd < 0) _exit(123);
            dup2(fd, STDOUT_FILENO);
            close(fd);
        } else {
            close(out_pipe[0]);
            dup2(out_pipe[1], STDOUT_FILENO);
            close(out_pipe[1]);
        }
        if (stderr_file != NULL) {
            int fd = open(stderr_file, O_WRONLY | O_CREAT | O_TRUNC, 0644);
            if (fd < 0) _exit(123);
            dup2(fd, STDERR_FILENO);
            close(fd);
        } else if (devnull >= 0) {
            dup2(devnull, STDERR_FILENO);
        }
        if (devnull >= 0) close(devnull);

        signal(SIGPIPE, SIG_DFL);
        execvp(cmd[0], cmd);
        _exit(errno == ENOENT ? 127 : 126);
    }

    /* Parent */
    close(sync_pipe[0]);
    if (stdout_file == NULL) {
        close(out_pipe[1]);
    }
    if (drain_cpu >= 0) {
        (void)pin_self(drain_cpu);
    }

#ifdef __linux__
    int fd_cyc = -1, fd_ins = -1, fd_brm = -1;
    int pmu_err = 0;
    if (want_pmu) {
        fd_cyc = open_hw_counter(pid, PERF_COUNT_HW_CPU_CYCLES);
        if (fd_cyc < 0) pmu_err = errno;
        fd_ins = open_hw_counter(pid, PERF_COUNT_HW_INSTRUCTIONS);
        if (fd_ins < 0 && pmu_err == 0) pmu_err = errno;
        fd_brm = open_hw_counter(pid, PERF_COUNT_HW_BRANCH_MISSES);
        if (fd_brm < 0 && pmu_err == 0) pmu_err = errno;
    }
#else
    (void)want_pmu;
#endif

    uint64_t t0 = now_ns();
    char go = 1;
    if (write(sync_pipe[1], &go, 1) != 1) {
        /* Child may have died; proceed to wait4. */
    }
    close(sync_pipe[1]);

    uint64_t stdout_bytes = 0;
    if (stdout_file == NULL) {
        /* Allocate drain buffer lazily after fork so child never inherits it. */
        const size_t cap = 1024 * 1024;
        unsigned char *buf = (unsigned char *)malloc(cap);
        if (buf == NULL) {
            close(out_pipe[0]);
            return 2;
        }
        for (;;) {
            ssize_t r = read(out_pipe[0], buf, cap);
            if (r > 0) {
                stdout_bytes += (uint64_t)r;
            } else if (r == 0) {
                break;
            } else if (errno == EINTR) {
                continue;
            } else {
                break;
            }
        }
        free(buf);
        close(out_pipe[0]);
    }

    int status = 0;
    struct rusage ru;
    memset(&ru, 0, sizeof(ru));
    pid_t w;
    do {
        w = wait4(pid, &status, 0, &ru);
    } while (w < 0 && errno == EINTR);
    uint64_t t1 = now_ns();
    if (w < 0) {
        perror("wait4");
        return 2;
    }

    int exit_code = -1;
    int term_sig = 0;
    if (WIFEXITED(status)) {
        exit_code = WEXITSTATUS(status);
    } else if (WIFSIGNALED(status)) {
        term_sig = WTERMSIG(status);
    }

    uint64_t user_us = (uint64_t)ru.ru_utime.tv_sec * 1000000ULL + (uint64_t)ru.ru_utime.tv_usec;
    uint64_t sys_us = (uint64_t)ru.ru_stime.tv_sec * 1000000ULL + (uint64_t)ru.ru_stime.tv_usec;
#ifdef __APPLE__
    uint64_t maxrss_kib = (uint64_t)ru.ru_maxrss / 1024ULL;
#else
    uint64_t maxrss_kib = (uint64_t)ru.ru_maxrss;
#endif

    printf("{\"exit_code\":%d,\"signal\":%d,\"wall_ns\":%" PRIu64 ",\"user_us\":%" PRIu64
           ",\"sys_us\":%" PRIu64 ",\"maxrss_kib\":%" PRIu64 ",\"minflt\":%ld,\"majflt\":%ld"
           ",\"inblock\":%ld,\"oublock\":%ld,\"nvcsw\":%ld,\"nivcsw\":%ld,\"stdout_bytes\":%" PRIu64,
           exit_code, term_sig, t1 >= t0 ? (t1 - t0) : (uint64_t)0, user_us, sys_us, maxrss_kib,
           ru.ru_minflt, ru.ru_majflt, ru.ru_inblock, ru.ru_oublock, ru.ru_nvcsw, ru.ru_nivcsw,
           stdout_bytes);

#ifdef __linux__
    if (want_pmu) {
        struct pmu_read cyc = {0, 0, 0}, ins = {0, 0, 0}, brm = {0, 0, 0};
        int ok_cyc = (fd_cyc >= 0 && read(fd_cyc, &cyc, sizeof(cyc)) == (ssize_t)sizeof(cyc));
        int ok_ins = (fd_ins >= 0 && read(fd_ins, &ins, sizeof(ins)) == (ssize_t)sizeof(ins));
        int ok_brm = (fd_brm >= 0 && read(fd_brm, &brm, sizeof(brm)) == (ssize_t)sizeof(brm));
        if (fd_cyc >= 0) close(fd_cyc);
        if (fd_ins >= 0) close(fd_ins);
        if (fd_brm >= 0) close(fd_brm);
        if (ok_cyc && ok_ins && ok_brm) {
            printf(",\"pmu\":{\"ok\":true"
                   ",\"cycles_u\":%" PRIu64 ",\"cycles_en\":%" PRIu64 ",\"cycles_run\":%" PRIu64
                   ",\"instructions_u\":%" PRIu64 ",\"instructions_en\":%" PRIu64 ",\"instructions_run\":%" PRIu64
                   ",\"branch_misses_u\":%" PRIu64 ",\"branch_misses_en\":%" PRIu64 ",\"branch_misses_run\":%" PRIu64 "}",
                   cyc.value, cyc.time_enabled, cyc.time_running,
                   ins.value, ins.time_enabled, ins.time_running,
                   brm.value, brm.time_enabled, brm.time_running);
        } else {
            printf(",\"pmu\":{\"ok\":false,\"errno\":%d}", pmu_err);
        }
    }
#endif
    printf("}\n");
    return 0;
}