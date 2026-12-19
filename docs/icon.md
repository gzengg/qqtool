# 应用图标

- 图形：**lucide `wrench`**（扳手），来源 https://github.com/lucide-icons/lucide/blob/main/icons/wrench.svg
- 许可：ISC License, Copyright (c) 2026, Lucide Contributors
- 底：1024×1024 圆角方块 + 青绿渐变（`#2ad3a4 → #10a179`），与界面强调色一致

## 重新生成

`build/icon.html` 是唯一的图形定义（内联 SVG），用任意 Chromium 内核无头截图即可重出 1024 PNG：

```bat
msedge --headless=new --disable-gpu --hide-scrollbars --default-background-color=00000000 ^
  --screenshot="E:\qqtool\build\icon-1024.png" --window-size=1024,1024 ^
  "file:///E:/qqtool/build/icon.html"
```

再由 `icon-1024.png` 生成 `build/icon.ico`（256–16 六档）与 `renderer/icon.png`（256，给窗口用）：

```py
from PIL import Image
src = Image.open("build/icon-1024.png").convert("RGBA")
src.save("build/icon.ico", sizes=[(256,256),(128,128),(64,64),(48,48),(32,32),(16,16)])
src.resize((256,256), Image.LANCZOS).save("renderer/icon.png")
```
