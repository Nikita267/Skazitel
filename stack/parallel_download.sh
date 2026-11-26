#!/usr/bin/env bash
# Параллельная загрузка большого файла с HF по диапазонам.
# parallel_download.sh <url> <файл> <размер_байт> [частей]
url="$1"; out="$2"; size="$3"; parts="${4:-8}"
dir="$(dirname "$out")"
base="$(basename "$out" .gguf)"
cd "$dir" || exit 1
pids=()
for ((i = 0; i < parts; i++)); do
  (
    start=$(( size * i / parts )); end=$(( size * (i + 1) / parts - 1 ))
    want=$(( end - start + 1 ))
    f="part_${base}_$i.bin"
    for try in $(seq 1 40); do
      have=0; [ -f "$f" ] && have=$(stat -c %s "$f")
      if [ "$have" -ge "$want" ]; then break; fi
      from=$(( start + have ))
      curl -sL --max-time 540 --speed-limit 20480 --speed-time 25 -r "$from-$end" -o - "$url" >> "$f"
      sleep 2
    done
  ) &
  pids+=($!)
done
for p in "${pids[@]}"; do wait "$p"; done
# проверка и сборка
total=0; ok=1
for ((i = 0; i < parts; i++)); do
  f="part_${base}_$i.bin"
  s=$(stat -c %s "$f" 2>/dev/null || echo 0)
  total=$(( total + s ))
  [ "$s" -ne $(( size * (i + 1) / parts - size * i / parts )) ] && ok=0 && echo "часть $i неполная: $s"
done
if [ "$ok" = 1 ]; then
  cat part_${base}_*.bin > "$out"
  rm -f part_${base}_*.bin
  echo "ГОТОВО: $out ($(stat -c %s "$out") байт)"
else
  echo "ОШИБКА: получено $total из $size; части сохранены для повторного запуска"
  exit 1
fi
