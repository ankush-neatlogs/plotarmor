"""What PlotArmor is told about the tools of tau2-bench, retail and airline. Version 2: as version 1, and
an answer with an error means that nothing was written.

Written on 28 December 2026, after the published conversations were played again with version 1 and before
any run with a model. Version 1 stays as it is, and both are reported.

Why: with version 1, guard refused 99 calls that came after an error of the same tool with other
arguments, such as a return with the right payment method after "Payment method should be the original
payment method". An error left the first try in doubt, and the corrected call then looked like a second
write to the same order. 76 of these calls were right: the tool alone carried them out.

This is not in a description. It is what the tools do: in the published conversations a write answered
with an error 394 times, and the database was the same after each of them. An owner knows this about the
tools, and docs/shield.md asks for it. The benchmark's own code warns that a tool may change something
before it fails, so this version can be wrong where version 1 is not.
"""

from __future__ import annotations

from measurements.tau2.declarations import DOMAINS, REQUEST_S, SHOWS_UP_S

__all__ = ["AN_ERROR_WROTE_NOTHING", "DOMAINS", "REQUEST_S", "SHOWS_UP_S", "VERSION"]

VERSION = "2"
AN_ERROR_WROTE_NOTHING = True
