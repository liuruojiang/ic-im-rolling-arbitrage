"""Regression for the December formal-day summary layout (six-component axis)."""
from datetime import date, datetime

import pytest

import ic_im_fear_grid_v1 as feed


FORMAL = (
    '<p class="fg-stat-label" id="fgSummaryDateLabel">最新正式日期</p>'
    '<p class="fg-stat-value" id="fgSummaryDate" style="font-size:22px">2026-12-01</p>'
    '<p class="fg-stat-label">恐惧贪婪指数</p>'
    '<p class="fg-stat-value fg-extreme-fear" id="fgSummaryScore">20.72</p>'
    '<p class="fg-stat-label" id="fgSummaryShortLabel">短期市场情绪（正式日终）</p>'
    '<p class="fg-stat-value fg-fear" id="fgSummaryShort">37.60</p>'
    '<p class="fg-stat-label">恐惧贪婪指数历史分位（正式日终）</p>'
    '<p class="fg-stat-value" style="font-size:22px">5.7%</p>'
    '<p class="fg-update">情绪说明文字，不是数据更新。</p>'
    '<p class="fg-update">正式日终历史数据：数据日 2026-12-01 · 更新 2026-12-02 06:19</p>'
)


def test_formal_summary_uses_old_six_component_metric():
    actual = feed._page_axes(FORMAL.encode())
    assert actual['day'] == date(2026, 12, 1)
    assert actual['legacy'] == 37.60
    assert actual['composite'] == 20.72
    assert actual['split'] is True
    assert actual['updated'] == datetime(2026, 12, 2, 6, 19, tzinfo=feed.BEIJING)


@pytest.mark.parametrize('change', [
    lambda s: s.replace('最新正式日期', '最新日期'),
    lambda s: s.replace('正式日终历史数据：', ''),
    lambda s: s.replace('短期市场情绪（正式日终）', '短期市场情绪'),
    lambda s: s.replace('数据日 2026-12-01', '数据日 2026-11-30'),
    lambda s: s + '<p class="fg-stat-label">最新日期</p><p class="fg-stat-value">2026-12-01</p>',
    lambda s: s + '<p class="fg-update">数据日 2026-12-01 · 更新 2026-12-02 06:19</p>',
    lambda s: s + '<p class="fg-stat-label">短期市场情绪</p><p class="fg-stat-value">37.60</p>',
    lambda s: s + '<p class="fg-stat-label">短期市场情绪（正式日终）</p><p class="fg-stat-value">37.60</p>',
    lambda s: s + '<p id="duplicateShort" class="fg-stat-label">短期市场情绪（正式日终）</p><p class="fg-stat-value">87</p>',
    lambda s: s + '<p class="fg-stat-label">短期市场情绪（正式日终）</p>',
    lambda s: s + '<p class="fg-stat-label">短期市场情绪（正式日终）',
    lambda s: s + '<p class="fg-update">正式日终历史数据：损坏',
    lambda s: s + '<p id="secondUpdate" class="fg-update">正式日终历史数据：<em>损坏</em></p>',
    lambda s: s.replace('短期市场情绪（正式日终）', '短期市场情绪（盘中估算）'),
    lambda s: s.replace('37.60', 'NaN'),
    lambda s: s.replace('37.60', '37.<script>anything</script>60'),
    lambda s: s.replace('class="fg-stat-value fg-fear" id="fgSummaryShort"',
                        'class="fg-stat-value fg-stat-label" id="fgSummaryShort"'),
])
def test_mixed_or_invalid_formal_layout_never_yields_old_six(change):
    with pytest.raises(RuntimeError):
        feed._parse_page(change(FORMAL).encode())


def test_missing_formal_legacy_keeps_composite_reference_only():
    raw = FORMAL.replace('短期市场情绪（正式日终）', '无短期数据').encode()
    actual = feed._page_axes(raw)
    assert actual['legacy'] is None
    assert actual['composite'] == 20.72
    with pytest.raises(RuntimeError):
        feed._parse_page(raw)


@pytest.mark.parametrize('wrapper', ['comment', 'escaped', 'script', 'template'])
def test_nonrendered_short_term_card_cannot_supply_grid_score(wrapper):
    start = FORMAL.index('<p class="fg-stat-label" id="fgSummaryShortLabel">')
    end = FORMAL.index('<p class="fg-stat-label">恐惧贪婪指数历史分位')
    card = FORMAL[start:end]
    hidden = {'comment': '<!--'+card+'-->', 'escaped': card.replace('<','&lt;').replace('>','&gt;'),
              'script': '<script>'+card+'</script>', 'template': '<template>'+card+'</template>'}[wrapper]
    raw = (FORMAL[:start] + hidden + FORMAL[end:]).encode()
    actual = feed._page_axes(raw)
    assert actual['legacy'] is None and actual['composite'] == 20.72


def test_attribute_order_is_not_metric_identity():
    raw = FORMAL.replace('class="fg-stat-label" id="fgSummaryShortLabel"',
                         'id="fgSummaryShortLabel" class="fg-stat-label"').encode()
    assert feed._page_axes(raw)['legacy'] == 37.60


def test_missing_composite_does_not_veto_formal_legacy():
    raw = FORMAL.replace('>恐惧贪婪指数</p>', '>无综合数据</p>').encode()
    actual = feed._page_axes(raw)
    assert actual['legacy'] == 37.60
    assert actual['composite'] is None


def test_formal_layout_matches_csv_on_previous_day_without_inventing_today(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 2, 14, 50, tzinfo=tz)

    csv = b'date,fear_greed_index,short_term_sentiment\n2026-12-01,20.72,37.60\n'
    monkeypatch.setattr(feed, 'datetime', Clock)
    monkeypatch.setattr(feed, '_validation_clock', lambda: Clock.now(feed.BEIJING))
    monkeypatch.setattr(feed, '_bounded_get', lambda url, limit: csv if url == feed.CSV_URL else FORMAL.encode())
    result = feed._fetch_score_uncached(date(2026, 12, 2), 'intraday')
    assert result['fear_greed_index'] is None
    assert result['fear_data_date'] is None
    assert result['fear_data_status'] == 'unavailable'
    assert result['fear_fallback_applied'] is False
    assert result['fear_csv_observations'] == {'2026-12-01': 37.60}
    assert result['fear_page_data_date'] == '2026-12-01'
    assert result['fear_page_value'] == 37.60
    assert result['fear_cross_validation'] == 'matched'
    assert result['fear_composite_reference']['value'] == 20.72
