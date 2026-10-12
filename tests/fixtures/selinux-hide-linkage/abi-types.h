/* TEST ONLY: userspace ABI fixture, not a kernel compilation. */
#include <assert.h>
#include <stddef.h>
typedef unsigned int u32;
typedef unsigned int gfp_t;
struct selinux_policy { int unused; };
struct call_record {
    struct selinux_policy *policy;
    const char *context;
    u32 length, *sid, def_sid;
    gfp_t flags;
    u32 *orig_sid;
    int *orig_rc;
};
extern struct call_record recorded;
extern int stub_return;
void exercise_internal(void);

#define KERNEL_VERSION(a, b, c) (((a) << 16) + ((b) << 8) + (c))
struct selinux_state { int initialized; struct selinux_policy *policy; };
