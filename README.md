# 高速公路匝道汇入控制实验

[实验代码和运行说明](merge_experiment/README.md) · [汇报材料](output/) · [实验数据与环境归档](https://github.com/qianmo1717-tba/merge-test/releases/tag/snapshot-20261227)

2026-12-27 的项目快照共 30,413 个文件，原始大小为 14,555,710,660 字节。[校验清单](PROJECT-SHA256.txt) 包含所有原始文件的 SHA-256 和相对路径。

[文件索引](FILE-INDEX.tsv) 按原始路径列出每个文件的存放位置和字节数。可搜索实验轮次，按需下载对应的分包。完整恢复需要下载 44 个实验分包、1 个环境分包和 5 个 ZIP 文件，共 4,205,785,014 字节。[附件校验清单](RELEASE-SHA256.txt) 可用于核对下载内容。

## 恢复实验数据

在仓库根目录分别解压 Release 中的所有 `runs-*.tar.zst`，即可还原 `merge_experiment/runs/`。每个压缩包可独立解压。`env-*.tar.zst` 收录当时的本机虚拟环境及缓存。跨机器运行时建议按实验说明重新安装依赖。

将 Release 中的 5 个原始 ZIP 文件原样保存到 `output/R09-R11_20261216/` 下。所有路径均相对于仓库根目录。
