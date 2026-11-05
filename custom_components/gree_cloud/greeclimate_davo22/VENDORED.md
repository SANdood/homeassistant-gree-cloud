# Vendored library

greeclimate_davo22 2.3.0, from https://github.com/davo22/greeclimate tag 2.3.0
(commit 9fd49dec3e668f2b5c4acd2b8a4e729c166475e3), GPL-3.0, LICENSE.txt alongside.

Vendored so Home Assistant does not call the package manager against GitHub on
every load: it cannot verify a URL requirement (util/package.py is_installed),
and 2.3.0 is not on PyPI. The only edit is absolute imports made relative.
Remove this directory when the fork moves to a PyPI release of the library.
