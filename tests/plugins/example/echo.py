"""The example plugin's own program (`python -m tests.plugins.example.echo WORD`): prints the word."""

import sys

if __name__ == "__main__":
    print(sys.argv[1])
