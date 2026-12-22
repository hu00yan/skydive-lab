#!/bin/sh
# Synthesize three "desktop" frames with a red target button at known pixels.
set -e
OUT=${1:-/tmp/skydive-frames}
mkdir -p "$OUT"
gen() { # name  w  h  bx by bw bh
  ffmpeg -v error -y -f lavfi -i "color=c=0xf2f3f5:s=$2x$3" \
    -vf "drawbox=x=0:y=0:w=$2:h=56:color=0xffffff@1:t=fill,\
drawbox=x=24:y=18:w=180:h=20:color=0xd0d4da@1:t=fill,\
drawbox=x=$4:y=$5:w=$6:h=$7:color=0xe5484d@1:t=fill,\
drawbox=x=120:y=300:w=920:h=18:color=0xc7ccd4@1:t=fill,\
drawbox=x=120:y=380:w=760:h=18:color=0xc7ccd4@1:t=fill" \
    -frames:v 1 "$OUT/$1.png"
  echo "$OUT/$1.png $4 $5 $6 $7"
}
gen scene_a 1280 800 1032 92 148 48
gen scene_b 1280 800 180 620 148 48
gen scene_c 1280 800 640 420 96 96

# scene_d is the two-button case from experiments/stability.py: "click the
# smaller of the two red buttons". Regenerating it here makes that experiment
# and the free-model sweep reproducible from this file alone.
gend() { # name w h
  ffmpeg -v error -y -f lavfi -i "color=c=0xf2f3f5:s=$2x$3" \
    -vf "drawbox=x=120:y=383:w=760:h=14:color=0xc7ccd4@1:t=fill,\
drawbox=x=198:y=200:w=98:h=96:color=0xe5484d@1:t=fill,\
drawbox=x=898:y=598:w=150:h=50:color=0xe5484d@1:t=fill" \
    -frames:v 1 "$OUT/$1.png"
  echo "$OUT/$1.png small=198+49,200+48 big=898+75,598+25"
}
gend scene_d 1280 800

# scene_e asks scene_d's question with an answer the picture can settle:
# 90x40 is smaller than 180x64 in width, height and area at once, so "the
# smaller one" is decidable rather than a matter of which metric you pick.
gene() { # name
  ffmpeg -v error -y -f lavfi -i "color=c=0xf2f3f5:s=1280x800" \
    -vf "drawbox=x=120:y=383:w=760:h=14:color=0xc7ccd4@1:t=fill,\
drawbox=x=300:y=240:w=90:h=40:color=0xe5484d@1:t=fill,\
drawbox=x=820:y=520:w=180:h=64:color=0xe5484d@1:t=fill" \
    -frames:v 1 "$OUT/$1.png"
  echo "$OUT/$1.png small=300+45,240+20 big=820+90,520+32"
}
gene scene_e

# scene_f is the under-specified case on purpose: three identical red buttons,
# so "click the red button" has no deterministic answer and a pruner has to say
# so instead of picking one.
genf() { # name
  ffmpeg -v error -y -f lavfi -i "color=c=0xf2f3f5:s=1280x800" \
    -vf "drawbox=x=400:y=300:w=120:h=40:color=0xe5484d@1:t=fill,\
drawbox=x=560:y=300:w=120:h=40:color=0xe5484d@1:t=fill,\
drawbox=x=720:y=300:w=120:h=40:color=0xe5484d@1:t=fill" \
    -frames:v 1 "$OUT/$1.png"
  echo "$OUT/$1.png a=400+60,300+20 b=560+60,300+20 c=720+60,300+20"
}
genf scene_f
genf scene_g   # same picture, under-specified instruction
