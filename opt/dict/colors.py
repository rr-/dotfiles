"""ANSI escape codes for the terminals that support it."""

COLOR_RESET = "\x1b[0m"
COLOR_HIGHLIGHT = "\x1b[38;5;%dm\x1b[48;5;%dm" % (223, 58)
COLOR_ERROR = "\x1b[38;5;%dm\x1b[48;5;%dm" % (196, 52)
COLOR_PROMPT = "\x1b[38;5;%dm\x1b[48;5;%dm" % (194, 64)
