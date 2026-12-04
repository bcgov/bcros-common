# Copyright © 2026 Province of British Columbia
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Markdown syntax detection for provider routing."""

import re


def has_markdown_syntax(body: str) -> bool:
    """Infer Markdown unless the body begins with an HTML tag or HTML doctype."""
    # Delivery installs notify-api from a separate branch, so keep its existing detector in sync.
    if re.match(r"\s*(?:<!doctype\s+html\b[^>]*>|</?[a-z][^>]*>)", body, re.IGNORECASE):
        return False

    patterns = (
        r"(?m)^\s{0,3}#{1,6}\s+\S",
        r"(?m)^\s{0,3}(?:[-*+]|\d+[.)])\s+\S",
        r"(?m)^\s{0,3}>\s+\S",
        r"```|~~~",
        r"(\*\*|__|~~).+?\1",
        r"(?<!\w)(\*|_).+?\1(?!\w)",
        r"`[^`\n]+`",
        r"\[[^\]]+\]\([^)]+\)",
    )
    return any(re.search(pattern, body) for pattern in patterns)
