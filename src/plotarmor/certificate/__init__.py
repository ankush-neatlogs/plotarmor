"""Assessment, certificates and their evidence. docs/certificates.md is the guide."""

from plotarmor.certificate import bundle
from plotarmor.certificate.assess import (
    assess_build,
    assess_production,
    from_results,
    pin,
    report_from_results,
)
from plotarmor.certificate.cost import COST, COST_LIMIT
from plotarmor.certificate.evidence import KINDS, StoredEvidence, gap, supported, unsupported
from plotarmor.certificate.issue import issue
from plotarmor.certificate.keys import (
    KeyList,
    LocalKey,
    PublicKey,
    Signer,
    SigningKeyError,
    SigningNotInstalled,
    key_id_of,
)
from plotarmor.certificate.policy import Comparable, Policy
from plotarmor.certificate.resolve import Baseline, resolve
from plotarmor.certificate.sign import (
    Expected,
    Revocations,
    certificate_id_of,
    open_certificate,
    revocations_of,
    revoke,
    sign,
    verify,
)

__all__ = [
    "COST",
    "COST_LIMIT",
    "Baseline",
    "Comparable",
    "Expected",
    "KINDS",
    "KeyList",
    "LocalKey",
    "Policy",
    "PublicKey",
    "Revocations",
    "Signer",
    "SigningKeyError",
    "SigningNotInstalled",
    "StoredEvidence",
    "assess_build",
    "assess_production",
    "bundle",
    "certificate_id_of",
    "from_results",
    "gap",
    "issue",
    "key_id_of",
    "open_certificate",
    "pin",
    "report_from_results",
    "resolve",
    "revocations_of",
    "revoke",
    "sign",
    "supported",
    "unsupported",
    "verify",
]
