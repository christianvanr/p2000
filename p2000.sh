#!/bin/bash
rtl_fm -f 169.65M -M fm -s 22050 -g 30 | multimon-ng -a FLEX -t raw /dev/stdin
