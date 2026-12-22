# tabulate（内部快照）

这是 [python-tabulate](https://github.com/astanin/python-tabulate) 0.9.0 的源码快照，
我们组的几个记账/报表小工具直接依赖这个目录里的 `tabulate` 包（没有走 pip 安装）。
许可证见 `LICENSE`（MIT）。

## 用法

```python
from tabulate import tabulate
print(tabulate([["spam", 41.9999], ["eggs", 451.0]], headers=["strings", "numbers"]))
```

常用参数：`headers`、`tablefmt`（plain/simple/grid/pipe/github/psql/rst/html/latex/tsv …）、
`floatfmt` / `intfmt`（可以是单个格式串，也可以是按列的列表）、`numalign` / `stralign` /
`colalign`、`missingval`、`showindex`、`disable_numparse`、`maxcolwidths`。

## 测试

```powershell
python -m pytest tests
```

`tests/conftest.py` 会把仓库根目录放到 `sys.path` 最前面，保证测的是本目录里的包。
