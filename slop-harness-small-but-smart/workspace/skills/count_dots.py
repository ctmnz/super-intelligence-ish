import sys

def count_dots(s):
    return s.count('.')

text = sys.argv[1] if len(sys.argv) > 1 else ''
print(count_dots(text))
