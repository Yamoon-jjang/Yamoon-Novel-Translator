"""config/zh_ordinary_words.txt 만들기 (개발용, 프로그램 실행에는 쓰지 않음).

    python tools/build_zh_ordinary_words.py <jieba의 dict.txt>

jieba 사전(MIT)에서 사람·땅·단체 이름을 뺀 일반 낱말만 고릅니다. 드물게 쓰이면서 성씨로 시작하는 낱말과
무협·판타지 용어는 이름·용어일 수 있어 넣지 않습니다.
"""
import sys
from pathlib import Path

SURNAMES = set('赵钱孙李周吴郑王冯陈卫蒋沈韩杨朱秦许何吕张孔曹严华金魏陶姜戚谢邹喻柏窦章苏潘葛范彭郎鲁韦马苗凤花方俞任袁柳'
               '史唐费廉岑薛雷贺倪汤罗毕郝安常乐于时傅齐康伍余顾孟黄和穆萧尹姚邵汪祁毛狄米贝明计成戴宋庞熊纪舒屈项祝董梁杜阮蓝闵'
               '季贾路江童颜郭梅盛林钟徐邱骆高夏蔡田胡凌霍万卢莫房丁邓洪包左石崔龚程陆翁段焦谷车侯全班秋宫宁甘武刘景龙叶白蒲乔温庄'
               '柴阎连习向古易廖耿文东欧沙游关红慕容上官司马诸葛南宫')
GENRE = set('斗气 真气 灵气 内力 法宝 法器 灵力 法力 仙人 练气 筑基 元婴 金丹 魔法 魔族 妖族 妖兽 灵兽 神兽 仙丹 丹药 符箓 '
            '阵法 结界 皇城 飞剑 魔兽 异能 丧尸 武当 少林 剑气 剑意 武林 江湖'.split())


def ordinary(line: str) -> str:
    word, freq, tag = line.split()
    n = int(freq)
    if not 2 <= len(word) <= 4 or n < 3 or not all('一' <= c <= '鿿' for c in word) or word in GENRE:
        return ''
    if tag[0] not in 'nvadtfzbrcmqslup' or tag in ('nr', 'ns', 'nt', 'nz', 'nrt', 'nrfg'):
        return ''
    if tag[0] == 'z' and n < 20 or n < 50 and len(word) < 4 and word[0] in SURNAMES:
        return ''
    return word


if __name__ == '__main__':
    words = sorted({w for w in map(ordinary, open(sys.argv[1], encoding='utf-8')) if w})
    out = Path(__file__).resolve().parent.parent / 'config' / 'zh_ordinary_words.txt'
    out.write_text('\n'.join(words) + '\n', encoding='utf-8', newline='\n')
    print(len(words))
