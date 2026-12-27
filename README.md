# media-metadata-cleaner

清理 MP4 中的特定标签，或移除图片附加信息并校验像素。

下载仓库，使用 Python 3.10 或更高版本。视频脚本只用标准库。图片脚本执行 `python -m pip install numpy Pillow` 安装依赖，也可加装 `opencv-python` 做第二次解码校验。

- `python remove_aigc.py 视频.mp4` 清理 AIGC、encoder、封装工具标签及特定 H.264 SEI，保留其他标签。分片 MP4 不支持，目标已存在时停止。
- `python strip_metadata.py 图片.png` 处理 PNG、APNG、JPEG 或 WebP。支持 `-r 目录` 递归处理。无元数据时跳过。色彩配置或方向标签移除后，查看器的显示效果可能变化。

默认在原文件名后加 `_clean`，也可用 `-o` 指定输出。图片脚本的 `--inplace` 会在验证后替换原图。
