"""Models trained on the historical incident dataset."""

import os

# joblib tries to count physical cores with a Windows tool that isn't always
# there and prints a long warning; the logical core count is fine for us.
os.environ.setdefault("LOKY_MAX_CPU_COUNT", str(os.cpu_count() or 1))
