/* TEST ONLY: separate TU with the exact six-argument SUSFS declaration. */
#include "abi-types.h"
#if defined(CONFIG_KSU_SUSFS) && LINUX_VERSION_CODE >= KERNEL_VERSION(6, 6, 0)
extern int security_context_to_sid_with_policy(struct selinux_policy *policy, const char *scontext, u32 scontext_len,
                                               u32 *sid, u32 def_sid, gfp_t gfp_flags);
#endif
int main(void)
{
    const int returns[] = {0, -22, -12, 7};
    for (unsigned int i = 0; i < sizeof(returns) / sizeof(returns[0]); ++i) {
        stub_return = returns[i];
#if defined(CONFIG_KSU_SUSFS) && LINUX_VERSION_CODE >= KERNEL_VERSION(6, 6, 0)
        struct selinux_policy policy;
        const char *context = "external";
        u32 sid = 0;
        assert(security_context_to_sid_with_policy(&policy, context, 8, &sid, 23, 29) == stub_return);
        assert(recorded.policy == &policy && recorded.context == context);
        assert(recorded.length == 8 && recorded.sid == &sid && sid == 101);
        assert(recorded.def_sid == 23 && recorded.flags == 29);
        assert(recorded.orig_sid == NULL && recorded.orig_rc == NULL);
#endif
        exercise_internal();
    }
    return 0;
}
