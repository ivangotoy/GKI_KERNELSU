/* Host fault injection only; this does not prove target kernel compilation. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#define CONFIG_KSU_SUSFS 1
#define INIT_PATH "/system/bin/init"
#define AT_FDCWD -100
#define AT_EMPTY_PATH 0x1000
#define MAX_ARG_STRINGS 99
#define PF_NPROC_EXCEEDED 1
#define RLIMIT_NPROC 0
#define UCOUNT_RLIMIT_NPROC 0
#define likely(x) (x)
#define unlikely(x) (x)
#define IS_ERR(x) ((intptr_t)(x) < 0)
#define PTR_ERR(x) ((int)(intptr_t)(x))
#define static_branch_likely(x) 0
#define static_branch_unlikely(x) 0
#define pr_warn_once(...) ((void)0)
struct filename { char *name; };
struct user_arg_ptr { int id; };
struct linux_binprm { int argc, envc, exec, p; const char *filename; };
struct task { int pid, flags; const char *comm; } task, *current = &task;
static struct filename *active;
static int stage, runner_fd, setup_count, closes, allocated, freed, put_count, executions, counts;
static bool retry_fails;
static int failed;
static bool runner(void) { return strcmp(active->name, INIT_PATH) != 0; }
static int fault(int n) { return stage == n && (runner_fd < 0 || runner() || retry_fails); }
static int susfs_is_current_proc_no_su(void) { return 0; }
static int ksu_handle_execveat(int *fd, struct filename **f, void *a, void *e, int *fl) { return -1; }
#define ksu_handle_execveat_sucompat ksu_handle_execveat
static int ksu_handle_post_execveat_sucompat(int *fd, struct filename **f, void *a, void *e, int *fl, int *r) { return 0; }
static int ksu_setup_preinit_file(struct filename **f, struct user_arg_ptr *a) {
    setup_count++; assert(a->id == 11);
    if (runner_fd < 0) return runner_fd;
    strcpy((*f)->name, "/proc/self/fd/0"); return runner_fd;
}
static void ksu_close_fd(int fd) { assert(fd == runner_fd); assert(allocated == freed); closes++; }
static int current_ucounts(void) { return 0; }
static int rlimit(int x) { return 0; }
static int is_rlimit_overlimit(int a, int b, int c) { return fault(1); }
static struct linux_binprm *alloc_bprm(int fd, struct filename *f) {
    assert(fd == AT_FDCWD); assert(f == active);
    counts = 0;
    if (fault(2)) return (void *)(intptr_t)-ENOMEM;
    struct linux_binprm *b = calloc(1, sizeof(*b)); b->filename = f->name; allocated++; return b;
}
static int count(struct user_arg_ptr a, int max) {
    assert(a.id == (++counts == 1 ? 11 : 22));
    if (fault(counts == 1 ? 3 : 4)) return -EFAULT;
    return 0;
}
static int bprm_stack_limits(struct linux_binprm *b) { return fault(5) ? -E2BIG : 0; }
static int copy_string_kernel(const char *s, struct linux_binprm *b) { return fault(*s ? 6 : 9) ? -EFAULT : 0; }
static int copy_strings(int n, struct user_arg_ptr a, struct linux_binprm *b) { return fault(a.id == 22 ? 7 : 8) ? -EFAULT : 0; }
static int bprm_execve(struct linux_binprm *b, int fd, struct filename *f, int flags) {
    assert(fd == AT_FDCWD && flags == 0 && f == active); executions++;
    return fault(10) ? -ENOEXEC : 0;
}
static void free_bprm(struct linux_binprm *b) { assert(b && !IS_ERR(b)); freed++; free(b); }
static void putname(struct filename *f) { assert(f == active); put_count++; }
/* ACTUAL_PRODUCER */
/* ACTUAL_CONSUMER */
int main(void) {
    for (int descriptor = -1; descriptor <= 7; descriptor += descriptor == -1 ? 1 : 7)
    for (int failure = 0; failure <= 10; failure++)
    for (int twice = 0; twice <= 1; twice++) {
        char name[64] = INIT_PATH; struct filename filename = { name }; active = &filename;
        task.pid = 1; task.flags = PF_NPROC_EXCEEDED; task.comm = "init";
        stage = failure; runner_fd = descriptor; retry_fails = twice;
        setup_count = closes = allocated = freed = put_count = executions = 0;
        int rc = do_execveat_common(AT_FDCWD, &filename, (struct user_arg_ptr){11}, (struct user_arg_ptr){22}, 0);
        bool recovery = descriptor >= 0 && failure != 0;
        bool ok = allocated == freed && put_count == 1 && setup_count == 1
               && closes == (recovery ? 1 : 0)
               && (!recovery || !strcmp(name, INIT_PATH))
               && (rc == ((failure && (twice || descriptor < 0)) ?
                   (failure == 1 ? -EAGAIN : failure == 2 ? -ENOMEM : failure == 5 ? -E2BIG : failure == 10 ? -ENOEXEC : -EFAULT) : 0));
        if (!ok) { fprintf(stderr, "fd=%d failure=%d retry_fails=%d rc=%d close=%d alloc=%d free=%d put=%d name=%s\n",
                          descriptor, failure, twice, rc, closes, allocated, freed, put_count, name); failed++; }
    }
    return failed ? 1 : 0;
}
