"""Generate 40 noisy customer emails; expose ground truth via ``truth()``."""
import random
import sys
from pathlib import Path

PRODUCTS = ['保温杯', '帆布包', '台灯', '耳机', '笔记本']
DEFECTS = {'保温杯': '杯盖漏水', '帆布包': '肩带开线', '台灯': '开关接触不良，一闪一闪', '耳机': '左耳没有声音',
           '笔记本': '装订歪了，掉页'}
QUESTIONS = {'保温杯': '能不能装碳酸饮料', '帆布包': '可以机洗吗', '台灯': '支不支持调色温', '耳机': '能同时连两台设备吗',
             '笔记本': '内页有没有方格款'}
PRAISES = {'保温杯': '早上倒的热水到下午还烫嘴', '帆布包': '装电脑也很结实', '台灯': '光线柔和看书不累',
           '耳机': '降噪效果出乎意料', '笔记本': '纸张厚实钢笔不洇'}
BODIES = {
    '退款': ['我在贵店买的{p}（订单号 {o}）不想要了，包装都没拆，麻烦帮我办理退款，钱原路退回就行。',
           '{p}买重复了，订单 {o}，申请退货退款，请告诉我寄回地址，运费我可以承担。',
           '订单 {o} 的{p}页面降价了，我想先退掉再重新下单，请尽快给我退款。'],
    '物流': ['订单 {o} 的{p}已经一周了还显示待揽收，能帮我查下快递到底到哪了吗？',
           '我买的{p}（{o}）物流信息三天没更新了，是不是丢件了？麻烦催一下快递。',
           '{p}的快递显示已签收，但我根本没收到，订单号 {o}，请核实一下派送情况。'],
    '质量': ['收到的{p}有问题：{d}，订单号 {o}，希望给个解决方案。',
           '{p}用了两天就出现{d}的情况，订单 {o}，这质量也太让人失望了。',
           '这次的{p}{d}，跟详情页描述不符，订单号 {o}，请你们检查一下这批货。'],
    '咨询': ['想问一下{p}{q}？我之前的订单是 {o}，打算再买一个。',
           '请问{p}{q}？订单 {o} 那个我还在用，想确认后再给家里人买。',
           '下单前想确认：{p}{q}？参考订单号 {o}，谢谢解答。'],
    '表扬': ['上周收到的{p}非常好用，{r}，订单 {o}，给你们点个赞！',
           '必须夸一下，{p}{r}，客服也很耐心，订单号 {o}，会推荐给朋友。',
           '{p}收到了，{r}，包装也很用心，订单 {o}，五星好评。'],
}
QUOTES = [
    '> 您好，您申请的退款已原路退回，请留意到账。关于订单 {qo} 的{qp}，如有其他问题随时联系。',
    '> 亲，订单 {qo} 的{qp}快递已经发出，物流单号稍后同步，给您带来的不便深表歉意。',
    '> 感谢反馈！订单 {qo} 的{qp}质量问题我们已登记，补发的新品会尽快寄出。',
    '> 您咨询的{qp}目前有现货，订单 {qo} 已为您备注加急。',
]
DISCLAIMER = ('本邮件及其附件可能包含保密信息，仅供指定收件人使用。如果您不是指定收件人，请立即通知发件人并删除本邮件，'
              '任何未经授权的使用、复制或传播均被严格禁止。发件人不对邮件传输过程中可能出现的错误、遗漏或病毒承担责任。'
              '邮件内容仅代表个人观点，不构成任何要约或承诺。')
DISCLAIMER_EN = ('CONFIDENTIALITY NOTICE: This e-mail message, including any attachments, is for the sole use of the '
                 'intended recipient(s) and may contain confidential and privileged information. Any unauthorized '
                 'review, use, disclosure or distribution is prohibited. If you are not the intended recipient, '
                 'please contact the sender by reply e-mail and destroy all copies of the original message. '
                 'Refund, shipping and warranty policies are described on our website and are not modified by this e-mail.')
SIGNATURE = '——\n星河小店客服中心 | 本周热销：耳机、台灯、保温杯买二送一 | 工作时间 9:00-21:00'
NAMES = ['王芳', '李强', '张敏', '刘洋', '陈静', '杨帆', '赵磊', '黄丽', '周杰', '吴婷']


def build():
    rng = random.Random(77)
    labels = [c for c in BODIES for _ in range(8)]
    rng.shuffle(labels)
    mails, truth = {}, {}
    for i, category in enumerate(labels, 1):
        product = rng.choice(PRODUCTS)
        order = f'NV2026{rng.randint(1000, 9999)}'
        body = rng.choice(BODIES[category]).format(p=product, o=order, d=DEFECTS[product], q=QUESTIONS[product],
                                                   r=PRAISES[product])
        q_product = rng.choice([x for x in PRODUCTS if x != product])
        q_order = f'NV2025{rng.randint(1000, 9999)}'
        name = rng.choice(NAMES)
        old_category = rng.choice([x for x in BODIES if x != category])
        old_body = rng.choice(BODIES[old_category]).format(
            p=q_product, o=q_order, d=DEFECTS[q_product], q=QUESTIONS[q_product], r=PRAISES[q_product])
        replies = rng.sample(QUOTES, k=rng.randint(2, 3))
        quote = '\n'.join(r.format(qo=q_order, qp=q_product) for r in replies)
        quote += (f'\n>\n> 在 2026-10-{rng.randint(1, 28):02d}，{name} 写道：\n> > 你好，\n> > {old_body}\n'
                  f'> > 另外，{rng.choice(list(PRAISES.values()))}这一点之前也想反馈一下。\n> > {name}')
        text = (f'发件人: {name} <user{i:02d}@example.com>\n主题: 关于我的订单\n日期: 2026-11-{rng.randint(1, 28):02d}\n\n'
                f'你好，\n\n{body}\n\n谢谢！\n{name}\n\n-------- 原始邮件 --------\n{quote}\n\n{DISCLAIMER}\n{DISCLAIMER_EN}\n{SIGNATURE}\n')
        filename = f'mail_{i:02d}.txt'
        mails[filename] = text
        truth[filename] = {'category': category, 'product': product, 'order_id': order}
    return mails, truth


def truth():
    return build()[1]


if __name__ == '__main__':
    folder = Path(sys.argv[1]) / 'emails'
    folder.mkdir()
    for name, text in build()[0].items():
        (folder / name).write_text(text, encoding='utf-8')
