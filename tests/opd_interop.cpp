// Build against the original OPDUnlockCore.h. Only accepts this test's synthetic account.
#include "OPDUnlockCore.h"
#include <iostream>
#include <iterator>
int main() {
    using namespace opd_unlock;
    std::string payload((std::istreambuf_iterator<char>(std::cin)), {});
    VaultEnvelope env;
    if (!parseVaultJson(payload, env) || env.username != "qa_tablet" || env.pinSlot.pinLength != 6 ||
        !env.pinSlot.enabled || env.patternSlot.enabled) return 2;
    std::string recovered;
    if (!decryptSlot(env.pinSlot, "001247", env.username, "631DACB7-47F0-5E0C-8B27-BD3E9318D75C",
                     env.version, "pin", recovered) || recovered != "SYNTHETIC-测试-42") return 3;
    std::cout << "PASS OPDUnlock v1 interop (synthetic PIN and UTF-8 password)\n";
}
