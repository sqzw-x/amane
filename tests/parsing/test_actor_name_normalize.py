"""演员名的落库取值测试: 去掉空白与尾部注记, 拉丁名保留空白, 归一是幂等的."""

import pytest

from amane.parsing import normalize_actor_name, split_actor_aliases


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # 日文姓名带书写间隔: 姓氏段内的空白不是姓名的一部分
        ("七嶋 舞", "七嶋舞"),
        ("乃木 絢愛", "乃木絢愛"),
        ("門脇 麥", "門脇麥"),
        # 全角空格与不换行空格同属书写间隔
        ("涼森　れむ", "涼森れむ"),
        ("涼森\u00a0れむ", "涼森れむ"),
        # 叠字符与长音符的类目不是汉字 / 假名, 但出现在日文姓名里是常态, 仍按东亚姓名处理
        ("佐々木 あき", "佐々木あき"),
        ("奈々 瀬", "奈々瀬"),
        ("ケーティー 花", "ケーティー花"),
        # 尾部无码注记各语言写法, 括号全角半角都认
        ("結希真琴(無碼)", "結希真琴"),
        ("結希真琴(无码)", "結希真琴"),
        ("神山ももか(Uncensored)", "神山ももか"),
        ("結希真琴（無碼）", "結希真琴"),
        ("  結希真琴(無碼)  ", "結希真琴"),
        # 叠了多层注记一次去净, 否则归一要跑两遍才收敛
        ("結希真琴(無碼)(無碼)", "結希真琴"),
        ("結希真琴（無碼）（無碼）", "結希真琴"),
        # 注记不在尾部: 不是站点注记, 原样保留
        ("結希真琴(無碼)改", "結希真琴(無碼)改"),
        # 拉丁姓名是「名 姓」, 空白分隔两段, 去掉会粘连
        ("Britney Dutch", "Britney Dutch"),
        ("Miu Aikawa", "Miu Aikawa"),
        ("Mayuki Itō", "Mayuki Itō"),
        # 西里尔 / 希腊 / 韩文 / 泰文同样是「名 姓」, 空格是分隔符
        ("Иван Петров", "Иван Петров"),
        ("Μαρία Ιωάννου", "Μαρία Ιωάννου"),
        ("김 지수", "김 지수"),
        ("John F Kennedy", "John F Kennedy"),
        # 含汉字但写作「名 姓」的罗马字名与中文名: 汉字姓名内部空白去掉
        ("相川 美羽", "相川美羽"),
        # 拉丁段之间的空格是名与姓的分隔, 后面跟东亚后缀也要留
        ("Miu Aikawa 2世", "Miu Aikawa2世"),
        ("Miu Aikawa", "Miu Aikawa"),
        # 别名括号里是另一套写法, 连拉丁别名一起收会让展示名分叉
        ("和葉みれい（藤白まき）", "和葉みれい（藤白まき）"),
        ("相川 美羽 (Miu Aikawa)", "相川美羽 (Miu Aikawa)"),
        # 全角字母是名字本身的写法, 不折叠
        ("公園女Ｌ", "公園女Ｌ"),
        ("公園女 Ｌ", "公園女Ｌ"),
        # 全角拉丁名整体是拉丁名, 两段之间的空格保留
        ("Ｍｉｕ Ａｉｋａｗａ", "Ｍｉｕ Ａｉｋａｗａ"),
        # 空名与纯空白
        ("", ""),
        ("   ", ""),
    ],
)
def test_normalize_actor_name(raw: str, expected: str) -> None:
    assert normalize_actor_name(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "七嶋 舞",
        "結希真琴(無碼)(無碼)",
        "相川 美羽 (Miu Aikawa)",
        "Britney Dutch",
        "Miu Aikawa 2世",
        "佐々木 あき",
        "",
    ],
)
def test_normalize_actor_name_idempotent(raw: str) -> None:
    """迁移与后续刮削会各跑一次, 因此归一必须收敛; 带别名的形态还要与拆名结果一致."""
    once = normalize_actor_name(raw)
    assert normalize_actor_name(once) == once
    assert split_actor_aliases(once)[0] == normalize_actor_name(split_actor_aliases(raw)[0])
