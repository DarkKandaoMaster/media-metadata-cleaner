# media-metadata-cleaner

清理 MP4 的指定标签，或移除 PNG、APNG、JPEG、WebP 的附加信息并比对解码像素。

安装 Python 3.10+，把样本放在脚本旁，按文件类型选择命令。视频仅需标准库。

```sh
python remove_aigc.py 视频.mp4
python -m pip install numpy Pillow
python strip_metadata.py 图片.png
```

默认另存为同目录的 `视频_clean.mp4` 或 `图片_clean.png`，可用 `-o` 指定路径。图片可用 `-r 目录` 递归处理，`--inplace` 会在验证通过后替换原图。无元数据时跳过。

MP4 仅处理 AIGC、encoder、封装工具标签和特定 H.264 SEI，不支持分片文件。macOS 和 Linux 的 MP4 输出目录需支持硬链接。图片方向、色彩显示可能变化，另存 JPEG 会丢弃尾部副图或视频。
