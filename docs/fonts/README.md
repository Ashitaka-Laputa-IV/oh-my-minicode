# 终端字体

`noto-sans-mono-cjk-sc-subset.woff2` 是 [Noto Sans Mono CJK SC](https://github.com/notofonts/noto-cjk) Regular 的子集，只含 `docs/index.html` 终端示意里用到的中文、符号和可打印 ASCII 字符，约 19 KB。许可见同目录 `OFL.txt`。

改了终端文案后需要重新生成，否则新字符会回退到系统字体：

```powershell
uvx --from fonttools --with brotli pyftsubset NotoSansMonoCJKsc-Regular.otf `
  --text-file=chars.txt --flavor=woff2 --no-hinting `
  --output-file=noto-sans-mono-cjk-sc-subset.woff2
```

`chars.txt` 里放终端用到的全部字符和可打印 ASCII（`U+0020`–`U+007E`）。
