"""Python 3.9+. Đặt cạnh LEZ_HaNoi_Boolean_v3.txt. Chạy file để kiểm thử.
matches(title=..., body=..., caption=..., description=..., hashtags=...) -> bool
True chỉ xác định ứng viên. Xác nhận chủ đề chính là LEZ Vành đai 1 Hà Nội
trước khi lấy bình luận. Chỉ truyền nội dung gốc, bỏ tên nguồn, quảng cáo và tin liên quan.
"""
import re
import unicodedata
from pathlib import Path

def norm(s):
    s = unicodedata.normalize("NFD",s.lower().replace("đ","d"))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+",s))

def parse(source):
    tokens = re.findall(r'"[^"]+"|\(|\)|\bAND\b|\bOR\b|\S+',source)
    pos = 0
    def atom():
        nonlocal pos
        t = tokens[pos]
        pos += 1
        if t == '(':
            node = expr()
            if tokens[pos] != ')':
                raise ValueError('Thiếu ngoặc đóng')
            pos += 1
            return node
        if not t.startswith('"'):
            raise ValueError(t)
        return t[1:-1]
    def expr():
        nonlocal pos
        node = atom()
        while pos<len(tokens) and tokens[pos] in ('AND','OR'):
            op = tokens[pos]
            pos += 1
            node = (op,node,atom())
        return node
    tree = expr()
    if pos!=len(tokens):
        raise ValueError('Thừa ký hiệu')
    return tree

TREE = parse(Path(__file__).with_name('LEZ_HaNoi_Boolean_v3.txt').read_text(encoding='utf-8-sig'))

def matches(title='',body='',caption='',description='',hashtags=()):
    if isinstance(hashtags,str):
        hashtags = re.split(r'[,;\s]+',hashtags)
    tags = {norm(t).replace(' ','') for t in hashtags or () if t}
    raw = []
    for val in (title,body,caption,description):
        s = unicodedata.normalize('NFC',val or '')
        tags.update(norm(t).replace(' ','') for t in re.findall(r'#(\w+)',s))
        raw.extend(re.split(r'#\w+',s))
    plain = [' '+norm(s)+' ' for s in raw]
    def test(node):
        if isinstance(node,tuple):
            op,l,r = node
            return (test(l) and test(r)) if op=='AND' else (test(l) or test(r))
        if node.startswith('#'):
            return norm(node).replace(' ','') in tags
        if node=='ban':
            return any(re.search(r'\bban\b',s,re.I) for s in raw)
        key = ' '+norm(node)+' '
        return any(key in s for s in plain)
    return test(TREE)

ROUNDUP = re.compile(r'^(?:\W|\d)*(?:ban tin|diem tin|cum tin|tin nhanh|tin nong|thoi su|bao chi trong ngay)\b')

def core_zone(text):
    s = norm(text)
    return bool(re.search(r'\bvung loi (?:ho )?hoan kiem\b', s)
                and re.search(r'\b(cam|han che) (?:co thoi diem )?(xe|phuong tien)\b', s))


def priority(title, description=''):
    """Xếp thứ tự duyệt, giữ ứng viên yếu để kiểm tra riêng."""
    s = norm(title + ' ' + description[:350])
    return bool(re.search(r'\b(phat thai thap|lez|low emission zones?|(?:cam|han che) xe (?:may )?xang)\b', s)
                or core_zone(s) or ('xe buyt' in s and 'vanh dai 1' in s)
                or ('hoan kiem' in s and 'khu vuc 1' in s and ('cam' in s.split() or 'han che' in s)))


def low_priority(text):
    """Bài nên đọc sau: chỉ khớp nhờ hashtag, là bản tin tổng hợp hoặc chỉ khớp ở phần sau. Không loại bài."""
    text = unicodedata.normalize('NFKC',text or '')
    return (not matches(body=re.sub(r'#\w+',' ',text)) or not matches(body=text[:600])
            or bool(ROUNDUP.match(norm(text[:120]))))

if __name__=='__main__':
    cases=[
        (True,dict(title='Vùng phát thải thấp',body='Hà Nội mở rộng thí điểm')),
        (True,dict(title='Hà Nội',body='Xe xăng ở khu vực 1, 2, 3')),
        (True,dict(caption='KV2 đổi xe',hashtags=['hanoi'])),
        (True,dict(title='HN',body='Khu vực III hỗ trợ đổi xe')),
        (True,dict(caption='#khuvuc3 #hanoi #xexang')),
        (True,dict(caption='#lezhanoi')),
        (True,dict(title='xe máy xăng VĐ1')),
        (True,dict(title='Cấm xe máy',description='Hoàn Kiếm')),
        (True,dict(title='Ha Noi',description='Low-emission zone')),
        (False,dict(title='Khu vực 2 cấm xe máy')),
        (False,dict(title='KV3 Hanoi tuyển sinh')),
        (False,dict(title='TP.HCM triển khai vùng phát thải thấp')),
        (False,dict(title='London LEZ')),
        (False,dict(title='Hà Nội bán xe máy')),
        (False,dict(title='Hà Nội đổi xe tại khu vực 11')),
        (False,dict(title='Hà Nội',body='Giảm giá điện thoại'))]
    for expected,data in cases:
        assert matches(**data)==expected, data
    assert low_priority('Xe xăng còn chạy được #camxexanghanoi')
    assert low_priority('ĐIỂM TIN SÁNG 1/7: Hà Nội thí điểm vùng phát thải thấp')
    assert not low_priority('Hà Nội thí điểm vùng phát thải thấp từ 1/7')
    assert core_zone('Hạn chế phương tiện ở vùng lõi Hoàn Kiếm')
    assert not core_zone('Cấm phương tiện ở vùng lõi Đà Nẵng')
    assert priority('Miễn phí xe buýt trong Vành đai 1')
    assert not priority('Cướp tiệm vàng Hà Nội', 'xe xăng')
    print(len(cases)+7,'tests OK')
