# 示例

三份表都是虚构的，坐标也不是真地方。想看看装好没有，在本 Skill 的文件夹里运行这一条（一行，不换行）：

```sh
python3 scripts/rank.py --shops examples/示例-店铺证据.csv --sources examples/示例-来源清单.csv --terms examples/示例-敏感词.txt --out 示例结果 --home-name "示例住处" --home-lat 30.0001 --home-lng 104.0002 --meal 2026-12-21T12:00+08:00 --max-km 8
```

应该看到“备选 2 家……有争议 1 家”。打开 `示例结果/备选单.md`，第一名是阿青砂锅，第二名是老巷川菜；街角饭馆有人说吃完闹肚子，单独列在“有争议”。看完把 `示例结果` 删掉。
