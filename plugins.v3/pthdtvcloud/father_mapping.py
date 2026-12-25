# -*- coding: utf-8 -*-
"""教父磁力站 media 级显式映射表（来自只读验证报告，按 dir/id 精确匹配）。

不要按模糊标题把真人/动画/美版等跨 TMDB 合并；未收录 media 请走保守回退或跳过。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple


@dataclass(frozen=True)
class FatherMediaMapping:
    dir: str
    father_id: str
    target_type: str  # "tv" / "movie"
    tmdb_id: int
    canonical_cn: str
    canonical_en: str
    year: int
    season: Optional[int] = None
    episode_start: Optional[int] = None
    episode_end: Optional[int] = None
    season_max: Optional[int] = None
    site_episode_offset: int = 0
    cumulative_offset: int = 0
    allow_season_package: bool = False
    allow_season_wide_range: bool = False
    clip_range: bool = False
    hard_episode_max: Optional[int] = None
    needs_review: bool = False
    review_reason: str = ""
    extra_title: str = ""
    site_title: str = ""
    site_ename: str = ""
    site_status: str = ""
    reject_markers: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def key(self) -> Tuple[str, str]:
        return (self.dir, self.father_id)


_RAW_MAPPINGS: Tuple[FatherMediaMapping, ...] = (
    FatherMediaMapping(
        dir='tv', father_id='4V6V', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=1, episode_start=1, episode_end=30, site_title='乡村爱情',
        site_ename='乡村爱情 第1季 / 乡村爱情1 / Rural Love Story', site_status='全30集·1080P·更新于 1年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='tv', father_id='X9p1', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=2, episode_start=1, episode_end=41, site_title='乡村爱情II',
        site_ename='乡村爱情2 / 乡村爱情 第2季', site_status='全41集·4K·更新于 1年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='tv', father_id='Z431', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=3, episode_start=1, episode_end=36, site_title='乡村爱情故事',
        site_ename='乡村爱情3 / 乡村爱情III / 乡村爱情Ⅲ前传 / 乡村爱情 第3季', site_status='全36集·4K·更新于 1年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='tv', father_id='4VPJ', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=5, episode_start=1, episode_end=44, site_title='乡村爱情小夜曲',
        site_ename='乡村爱情5 / 乡村爱情 第5季', site_status='全44集·4K·更新于 1年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='tv', father_id='7lvJ', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=8, episode_start=1, episode_end=65, site_title='乡村爱情浪漫曲',
        site_ename='乡村爱情8 / 乡村爱情 第8季 / Country Love Romance', site_status='全65集·1080P·更新于 8年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='tv', father_id='qZor', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=9, episode_start=1, episode_end=60, site_title='乡村爱情进行曲',
        site_ename='乡村爱情9 / 乡村爱情 第9季', site_status='全60集·1080P·更新于 8年前，磁力数=2'
    ),
    FatherMediaMapping(
        dir='tv', father_id='YkPY', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=10, episode_start=1, episode_end=60, site_title='乡村爱情协奏曲',
        site_ename='乡村爱情10 / 乡村爱情故事10 / 乡村爱情 第10季', site_status='全60集·1080P·更新于 8年前，磁力数=4'
    ),
    FatherMediaMapping(
        dir='tv', father_id='2RqJ', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=11, episode_start=1, episode_end=60, site_title='乡村爱情11',
        site_ename='乡村爱情11狂欢曲 / 乡村爱情 第11季', site_status='全60集·1080P·更新于 7年前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='tv', father_id='yD5L', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=12, episode_start=1, episode_end=60, site_title='乡村爱情12',
        site_ename='乡村爱情第十二部 / 乡村爱情 第12季', site_status='全60集·1080P·更新于 6年前，磁力数=2'
    ),
    FatherMediaMapping(
        dir='tv', father_id='1bk3', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=13, episode_start=1, episode_end=40, site_title='乡村爱情13',
        site_ename='（空）', site_status='全40集·4K·更新于 2年前，磁力数=3'
    ),
    FatherMediaMapping(
        dir='tv', father_id='r3wk', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=14, episode_start=1, episode_end=40, site_title='乡村爱情14',
        site_ename='乡村爱情 第14季', site_status='全40集·4K·更新于 4年前，磁力数=4'
    ),
    FatherMediaMapping(
        dir='tv', father_id='a1EX', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=15, episode_start=1, episode_end=40, site_title='乡村爱情15',
        site_ename='（空）', site_status='全40集·4K·更新于 1年前，磁力数=10'
    ),
    FatherMediaMapping(
        dir='tv', father_id='eNRQ', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=16, episode_start=1, episode_end=40, site_title='乡村爱情16',
        site_ename='乡村爱情 第16季', site_status='全40集·4K·更新于 2年前，磁力数=12'
    ),
    FatherMediaMapping(
        dir='tv', father_id='BXG9', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=17, episode_start=1, episode_end=40, site_title='乡村爱情17',
        site_ename='（空）', site_status='全40集·4K·更新于 1年前，磁力数=8'
    ),
    FatherMediaMapping(
        dir='tv', father_id='P6MP', target_type='tv', tmdb_id=49036, canonical_cn='乡村爱情',
        canonical_en='Country Love', year=2006, season=18, episode_start=1, episode_end=40, site_title='乡村爱情18',
        site_ename='乡村爱情 第18季 / 乡爱18', site_status='全40集·4K·更新于 9月前，磁力数=8'
    ),
    FatherMediaMapping(
        dir='tv', father_id='V94j', target_type='tv', tmdb_id=249359, canonical_cn='象牙山的好人们',
        canonical_en='Good Folks of Xiangya Mountain', year=2024, season=1, episode_start=1, episode_end=30,
        site_title='象牙山的好人们', site_ename='乡村爱情番外篇', site_status='全30集·4K·更新于 2年前，磁力数=6'
    ),
    FatherMediaMapping(
        dir='tv', father_id='KdYY', target_type='tv', tmdb_id=81500, canonical_cn='斗破苍穹',
        canonical_en='Fights Break Sphere', year=2018, season=1, episode_start=1, episode_end=45, site_title='斗破苍穹',
        site_ename='斗破苍穹第一季 / 斗破苍穹电视剧版 / BATTLE THROUGH THE HEAVEN / Fights Break Sphere',
        site_status='全45集·4K·更新于 2年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='tv', father_id='3N82', target_type='tv', tmdb_id=241007, canonical_cn='斗破苍穹之少年归来', canonical_en='',
        year=2023, season=1, episode_start=1, episode_end=34, site_title='斗破苍穹之少年归来',
        site_ename='斗破苍穹电视剧版 第二季 / 斗破苍穹2 / 斗破苍穹 第二季', site_status='全34集·4K·更新于 2年前，磁力数=4'
    ),
    FatherMediaMapping(
        dir='ac', father_id='XyR8', target_type='tv', tmdb_id=79481, canonical_cn='斗破苍穹',
        canonical_en='Fights Break Sphere', year=2017, season=1, episode_start=1, episode_end=12,
        site_title='斗破苍穹 第一季', site_ename='斗破苍穹动画版 / Fights Break Sphere', site_status='全12集·4K·更新于 1年前，磁力数=8'
    ),
    FatherMediaMapping(
        dir='ac', father_id='2wrK', target_type='tv', tmdb_id=79481, canonical_cn='斗破苍穹',
        canonical_en='Fights Break Sphere', year=2017, season=2, episode_start=1, episode_end=12,
        cumulative_offset=12, site_title='斗破苍穹 第二季', site_ename='斗破苍穹动画版 第二季 / 斗破苍穹 第13-24集',
        site_status='全12集·4K·更新于 2年前，磁力数=6'
    ),
    FatherMediaMapping(
        dir='ac', father_id='YXL7', target_type='tv', tmdb_id=79481, canonical_cn='斗破苍穹',
        canonical_en='Fights Break Sphere', year=2017, season=3, episode_start=1, episode_end=12,
        cumulative_offset=24, site_title='斗破苍穹 第三季', site_ename='斗破苍穹动画版 第三季 / 斗破苍穹 第25-36集',
        site_status='全12集·4K·更新于 2年前，磁力数=4'
    ),
    FatherMediaMapping(
        dir='ac', father_id='QxDg', target_type='tv', tmdb_id=79481, canonical_cn='斗破苍穹',
        canonical_en='Fights Break Sphere', year=2017, season=4, episode_start=1, episode_end=24,
        cumulative_offset=36, site_title='斗破苍穹 第四季', site_ename='斗破苍穹动画版 第四季 / 斗破苍穹 第37-60集',
        site_status='全24集·1080P·更新于 2年前，磁力数=4'
    ),
    FatherMediaMapping(
        dir='ac', father_id='Ng43', target_type='tv', tmdb_id=79481, canonical_cn='斗破苍穹', canonical_en='', year=2017,
        season=0, episode_start=3, episode_end=5, site_episode_offset=2, site_title='斗破苍穹 特别篇2',
        site_ename='斗破苍穹特别篇2沙之澜歌', site_status='全3集·4K·更新于 2年前，磁力数=3'
    ),
    FatherMediaMapping(
        dir='ac', father_id='OkEd', target_type='tv', tmdb_id=79481, canonical_cn='斗破苍穹', canonical_en='', year=2017,
        season=0, episode_start=6, episode_end=18, site_episode_offset=5, site_title='斗破苍穹 特别篇3',
        site_ename='斗破苍穹三年之约', site_status='全13集·4K·更新于 2年前，磁力数=2'
    ),
    FatherMediaMapping(
        dir='ac', father_id='GEvK', target_type='tv', tmdb_id=79481, canonical_cn='斗破苍穹',
        canonical_en='Fights Break Sphere', year=2017, season=5, episode_start=1, episode_end=52, season_max=219,
        allow_season_package=True, cumulative_offset=60, site_title='斗破苍穹 年番1',
        site_ename='斗破苍穹年番 第1-52集 / 斗破苍穹 第61-112集 / 斗破苍穹 第五季 / Fights Break Sphere Ⅴ',
        site_status='全52集·4K·更新于 25天前，磁力数=4'
    ),
    FatherMediaMapping(
        dir='ac', father_id='bQkO', target_type='tv', tmdb_id=79481, canonical_cn='斗破苍穹',
        canonical_en='Fights Break Sphere', year=2017, season=5, episode_start=53, episode_end=105, season_max=219,
        cumulative_offset=60, site_title='斗破苍穹 年番2',
        site_ename='斗破苍穹 年番二 / 斗破苍穹年番 第53-105集 / 斗破苍穹 第113-165集 / 斗破苍穹 第六季 / Fights Break Sphere VI',
        site_status='全53集·4K·更新于 1年前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='ac', father_id='YQjM', target_type='tv', tmdb_id=79481, canonical_cn='斗破苍穹',
        canonical_en='Fights Break Sphere', year=2017, season=5, episode_start=106, episode_end=157, season_max=219,
        cumulative_offset=60, site_title='斗破苍穹 年番3',
        site_ename='斗破苍穹 年番三 / 斗破苍穹年番 第106-157集 / 斗破苍穹 第166-217集 / 斗破苍穹 第七季 / Fights Break Sphere',
        site_status='全52集·4K·更新于 1年前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='ac', father_id='3QAn', target_type='tv', tmdb_id=79481, canonical_cn='斗破苍穹',
        canonical_en='Fights Break Sphere', year=2017, season=5, episode_start=158, episode_end=209, season_max=219,
        cumulative_offset=60, site_title='斗破苍穹 年番4', site_ename='斗破苍穹 年番 第158-209集 / 斗破苍穹 第218-269集 / 斗破苍穹 第八季',
        site_status='预告·更至 2/52集·更新于 1年前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='tv', father_id='Z4wQ', target_type='tv', tmdb_id=243224, canonical_cn='凡人修仙传',
        canonical_en='The Immortal Ascension', year=2025, season=1, episode_start=1, episode_end=30,
        site_title='凡人修仙传', site_ename='The Immortal Ascension', site_status='全30集·4KHDR·更新于 1年前，磁力数=14'
    ),
    FatherMediaMapping(
        dir='ac', father_id='gOXb', target_type='tv', tmdb_id=106449, canonical_cn='凡人修仙传',
        canonical_en="A Record of Mortal's Journey to Immortality", year=2020, season=1, episode_start=1,
        episode_end=17, season_max=213, allow_season_wide_range=True, site_title='凡人修仙传：风起天南',
        site_ename="凡人修仙传 第一季 / 凡人修仙传 第1-17集 / 凡人修仙传之风起天南 / 凡人修仙传之凡人风起天南 / A Record of Mortal's Journey to Immortality",
        site_status='全17集·4K·更新于 11月前，磁力数=8'
    ),
    FatherMediaMapping(
        dir='ac', father_id='kV2a', target_type='tv', tmdb_id=106449, canonical_cn='凡人修仙传', canonical_en='',
        year=2020, season=1, episode_start=18, episode_end=21, season_max=213, allow_season_wide_range=True,
        site_title='凡人修仙传：燕家堡之战', site_ename='凡人修仙传 第一季特别篇 / 凡人修仙传 特别篇 / 凡人修仙传 第18-21集',
        site_status='全4集·1080P·更新于 5年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='ac', father_id='NgBK', target_type='tv', tmdb_id=106449, canonical_cn='凡人修仙传', canonical_en='',
        year=2020, season=1, episode_start=22, episode_end=46, season_max=213, allow_season_wide_range=True,
        site_title='凡人修仙传：魔道争锋',
        site_ename="凡人修仙传 第22-46集 / 凡人修仙传年番1之魔道争锋 / 凡人修仙传 第二季之魔道争锋 / A Record of A Mortal's Journey to Immortality / A Mortal's Journey",
        site_status='全25集·1080P·更新于 4年前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='ac', father_id='8EN4', target_type='tv', tmdb_id=106449, canonical_cn='凡人修仙传', canonical_en='',
        year=2020, season=1, episode_start=47, episode_end=60, season_max=213, allow_season_wide_range=True,
        site_title='凡人修仙传：再别天南',
        site_ename="凡人修仙传 第47-60集 / 凡人修仙传年番1之再别天南篇 / 凡人修仙传 第二季之再别天南篇 / 凡人修仙传之再别天南篇 / A Mortal's Journey / A Record of A Mortal's Journey to Immortality",
        site_status='全14集·1080P·更新于 4年前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='ac', father_id='x8ZV', target_type='tv', tmdb_id=106449, canonical_cn='凡人修仙传', canonical_en='',
        year=2020, season=1, episode_start=61, episode_end=72, season_max=213, allow_season_wide_range=True,
        site_title='凡人修仙传：初入星海',
        site_ename="凡人修仙传 第61-72集 / 凡人修仙传年番1初入星海 / 凡人修仙传 第二季之初入星海 / 凡人修仙传之乱星海篇 / 凡人修仙传：乱星海 / A Mortal's Journey",
        site_status='全12集·1080P·更新于 4年前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='ac', father_id='vNKG', target_type='tv', tmdb_id=106449, canonical_cn='凡人修仙传', canonical_en='',
        year=2020, season=1, episode_start=73, episode_end=124, season_max=213, allow_season_wide_range=True,
        site_title='凡人修仙传：星海飞驰',
        site_ename="凡人修仙传 第73-124集 / 凡人修仙传年番2 / 凡人修仙传 第三季 / 凡人修仙传 新年番 / 凡人修仙传：星海飞驰篇 / 凡人修仙传：星海飞驰序章+星海飞驰篇 / 凡人修仙传之虚天战纪 / A Mortal's Journey / A Record of Mortal's Journey to Immortality",
        site_status='全52集·1080P·更新于 1年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='ac', father_id='pwVW', target_type='tv', tmdb_id=106449, canonical_cn='凡人修仙传', canonical_en='',
        year=2020, season=1, episode_start=125, episode_end=152, season_max=213, allow_season_wide_range=True,
        site_title='凡人修仙传：外海风云\u200e',
        site_ename="凡人修仙传 第125-152集 / 凡人修仙传 年番3之外海风云 / 凡人修仙传 年番三之外海风云 / 凡人修仙传 第四季之外海风云 / 凡人修仙传之外海风云 / A Mortal's Journey Season 4",
        site_status='全28集·4K·更新于 11月前，磁力数=2'
    ),
    FatherMediaMapping(
        dir='ac', father_id='nBbR', target_type='tv', tmdb_id=106449, canonical_cn='凡人修仙传', canonical_en='',
        year=2020, season=1, episode_start=153, episode_end=176, season_max=213, allow_season_wide_range=True,
        site_title='凡人修仙传：重返天南',
        site_ename="凡人修仙传 第153-176集 / 凡人修仙传 年番3之重返天南 / 凡人修仙传 第四季之重返天南 / A Mortal's Journey：Return to Tiannan / A Mortal's Journey 7",
        site_status='全24集·4K·更新于 10月前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='ac', father_id='Ybeo', target_type='tv', tmdb_id=106449, canonical_cn='凡人修仙传', canonical_en='',
        year=2020, season=1, episode_start=177, episode_end=205, season_max=213, allow_season_wide_range=True,
        clip_range=True, hard_episode_max=205, site_title='凡人修仙传 年番4',
        site_ename="凡人修仙传 第177-228集 / 凡人修仙传 年番4之慕兰之战 / 凡人修仙传：慕兰之战 / 凡人修仙传 第五季 / 凡人修仙传 第五季之慕兰之战 / 凡人慕兰之战 / A Mortal's Journey 5 / A Mortal's Journey: Fighting in Mulan Grassland",
        site_status='更至 29/52集·周六更·4K·更新于 5天前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='ac', father_id='P8Pr', target_type='tv', tmdb_id=124003, canonical_cn='完美世界',
        canonical_en='Perfect World', year=2021, season=1, episode_start=1, episode_end=26, season_max=338,
        site_title='完美世界 第一季', site_ename='完美世界动画版 / 完美世界 第1-26集 / Perfect World',
        site_status='全26集·4K·更新于 1年前，磁力数=3'
    ),
    FatherMediaMapping(
        dir='ac', father_id='lP5O', target_type='tv', tmdb_id=124003, canonical_cn='完美世界',
        canonical_en='Perfect World', year=2021, season=1, episode_start=27, episode_end=78, season_max=338,
        site_title='完美世界 第二季', site_ename='完美世界动画版 / 完美世界 第27-78集 / 完美世界+双石大战特别篇 / Perfect World',
        site_status='全52集·1080P·更新于 1年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='ac', father_id='WQK7', target_type='tv', tmdb_id=124003, canonical_cn='完美世界',
        canonical_en='Perfect World', year=2021, season=1, episode_start=79, episode_end=130, season_max=338,
        site_title='完美世界 第三季', site_ename='完美世界动画版 / 完美世界 第79-130集 / 完美世界+七神下界特别篇 / Perfect World',
        site_status='全52集·1080P·更新于 1年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='ac', father_id='57O7', target_type='tv', tmdb_id=124003, canonical_cn='完美世界',
        canonical_en='Perfect World', year=2021, season=1, episode_start=131, episode_end=182, season_max=338,
        site_title='完美世界 第四季', site_ename='完美世界动画版 / 完美世界 第131-182集 / 完美世界+天命永绝+战王之殇+ 三石战宁川特别篇 / Perfect World',
        site_status='全52集·1080P·更新于 2年前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='ac', father_id='kVMe', target_type='tv', tmdb_id=124003, canonical_cn='完美世界',
        canonical_en='Perfect World', year=2021, season=1, episode_start=183, episode_end=234, season_max=338,
        site_title='完美世界 第五季', site_ename='完美世界 第183-234集 / 完美世界动画版 / Perfect World Season 5',
        site_status='全52集·1080P·更新于 1年前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='ac', father_id='8Ex8', target_type='tv', tmdb_id=124003, canonical_cn='完美世界',
        canonical_en='Perfect World', year=2021, season=1, episode_start=235, episode_end=286, season_max=338,
        site_title='完美世界 第六季', site_ename='完美世界 第235-286集 / 完美世界 3D动画版 / Perfect World 6',
        site_status='预告·共52集·更新于 1年前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='ac', father_id='rzoj', target_type='tv', tmdb_id=224839, canonical_cn='遮天',
        canonical_en='Shrouding the Heavens', year=2023, season=1, episode_start=1, episode_end=53, season_max=208,
        site_title='遮天 年番1', site_ename='遮天第一季：缘起 / 遮天 动画版 / Shrouding the Heavens',
        site_status='全53集·1080P·更新于 1年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='ac', father_id='kVWD', target_type='tv', tmdb_id=224839, canonical_cn='遮天', canonical_en='', year=2023,
        season=1, episode_start=53, episode_end=104, needs_review=True,
        review_reason='遮天年番2 集号边界存在 53/52 与 104/107 冲突，暂不自动匹配',
        site_title='遮天 年番2',
        site_ename='遮天 第53-104集 / 遮天 第二季 / 遮天第二季：初芒 / Shrounding the Heavens',
        site_status='全53集·1080P·更新于 1年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='ac', father_id='8EJw', target_type='tv', tmdb_id=224839, canonical_cn='遮天', canonical_en='', year=2023,
        season=1, episode_start=107, episode_end=156, needs_review=True, review_reason='遮天年番3 集号边界待人工确认，暂不自动匹配',
        site_title='遮天 年番3', site_ename='遮天 年番三 / 遮天 第三部 / 遮天 第107-156集 / Shrounding the Heavens Ⅲ',
        site_status='预告·共50集·更新于 1年前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='ac', father_id='QgJG', target_type='tv', tmdb_id=229192, canonical_cn='沧元图',
        canonical_en='The Demon Hunter', year=2023, season=1, episode_start=1, episode_end=26, season_max=121,
        site_title='沧元图', site_ename='The Demon Hunter', site_status='全26集·4K·更新于 1年前，磁力数=6'
    ),
    FatherMediaMapping(
        dir='ac', father_id='ojxy', target_type='tv', tmdb_id=229192, canonical_cn='沧元图', canonical_en='', year=2023,
        season=1, episode_start=27, episode_end=30, season_max=121, site_title='沧元图 东宁府番外篇',
        site_ename='沧元图 第27-30集 / Azure Legacy SP', site_status='全4集·4K·更新于 2年前，磁力数=3'
    ),
    FatherMediaMapping(
        dir='ac', father_id='lKvB', target_type='tv', tmdb_id=229192, canonical_cn='沧元图', canonical_en='', year=2023,
        season=1, episode_start=31, episode_end=59, season_max=121, site_title='沧元图2',
        site_ename='沧元图 第二季 / 沧元图 第31-59集 / Azure Legacy 2 / The Demon Hunter 2',
        site_status='全29集·4K·更新于 6月前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='ac', father_id='WWP9', target_type='tv', tmdb_id=229192, canonical_cn='沧元图', canonical_en='', year=2023,
        season=1, episode_start=60, episode_end=93, needs_review=True, review_reason='沧元图3 起止范围与 TMDB 集数不一致，暂不自动匹配',
        site_title='沧元图3', site_ename='沧元图 第三季 / 沧元图年番 / Azure Legacy 3 / The Demon Hunter 3',
        site_status='预告·更至 34/52集·更新于 6月前，磁力数=0'
    ),
    FatherMediaMapping(
        dir='ac', father_id='OAWO', target_type='tv', tmdb_id=206343, canonical_cn='神墓',
        canonical_en='Tomb of Fallen Gods', year=2022, season=1, episode_start=1, episode_end=16,
        site_title='神墓 第一季', site_ename='神墓之辰南觉醒 / 神墓之辰南觉醒 第01-16集 / Tomb of Fallen Gods',
        site_status='全16集·4K·更新于 1年前，磁力数=10'
    ),
    FatherMediaMapping(
        dir='ac', father_id='OAgR', target_type='tv', tmdb_id=206343, canonical_cn='神墓',
        canonical_en='Tomb of Fallen Gods', year=2022, season=2, episode_start=1, episode_end=27,
        cumulative_offset=16, site_title='神墓 第二季',
        site_ename='神墓2 / 神墓之学城风云篇 / 神墓2之邪道暗影篇 / 神墓之辰南觉醒 第17-43集 / Tomb of Fallen Gods',
        site_status='全27集·4K·更新于 1年前，磁力数=9'
    ),
    FatherMediaMapping(
        dir='ac', father_id='xE6E', target_type='tv', tmdb_id=206343, canonical_cn='神墓',
        canonical_en='Tomb of Fallen Gods', year=2022, season=3, episode_start=1, episode_end=52, site_title='神墓 年番',
        site_ename='神墓3 / 神墓 第三季 / 神墓 重制版 / Tomb of Fallen Gods Ⅲ / Tomb of Fallen Gods 3',
        site_status='全52集·4K·更新于 4月前，磁力数=4'
    ),
    FatherMediaMapping(
        dir='tv', father_id='7l25', target_type='tv', tmdb_id=66732, canonical_cn='怪奇物语',
        canonical_en='Stranger Things', year=2016, season=1, episode_start=1, episode_end=8, site_title='怪奇物语 第一季',
        site_ename='Montauk', site_status='全8集·4K原盘DV·更新于 1月前，磁力数=44'
    ),
    FatherMediaMapping(
        dir='tv', father_id='qZkn', target_type='tv', tmdb_id=66732, canonical_cn='怪奇物语',
        canonical_en='Stranger Things', year=2016, season=2, episode_start=1, episode_end=9, site_title='怪奇物语 第二季',
        site_ename='（空）', site_status='全9集·4K原盘DV·更新于 3月前，磁力数=35'
    ),
    FatherMediaMapping(
        dir='tv', father_id='Q3Ej', target_type='tv', tmdb_id=66732, canonical_cn='怪奇物语',
        canonical_en='Stranger Things', year=2016, season=3, episode_start=1, episode_end=8, site_title='怪奇物语 第三季',
        site_ename='（空）', site_status='全8集·4K原盘DV·更新于 3月前，磁力数=28'
    ),
    FatherMediaMapping(
        dir='tv', father_id='D2ay', target_type='tv', tmdb_id=66732, canonical_cn='怪奇物语',
        canonical_en='Stranger Things', year=2016, season=4, episode_start=1, episode_end=9, site_title='怪奇物语 第四季',
        site_ename='Montauk', site_status='全9集·4K原盘DV·更新于 2月前，磁力数=42'
    ),
    FatherMediaMapping(
        dir='tv', father_id='Q120', target_type='tv', tmdb_id=66732, canonical_cn='怪奇物语',
        canonical_en='Stranger Things', year=2016, season=5, episode_start=1, episode_end=8, site_title='怪奇物语 第五季',
        site_ename='怪奇物语最终季', site_status='全8集·4KDVHDR·更新于 4月前，磁力数=38'
    ),
    FatherMediaMapping(
        dir='tv', father_id='58jy', target_type='tv', tmdb_id=84958, canonical_cn='洛基', canonical_en='Loki',
        year=2021, season=1, episode_start=1, episode_end=6, site_title='洛基 第一季', site_ename='洛奇 / 洛基传 / Loki',
        site_status='全6集·4K原盘DV·更新于 1月前，磁力数=28'
    ),
    FatherMediaMapping(
        dir='tv', father_id='lgJw', target_type='tv', tmdb_id=84958, canonical_cn='洛基', canonical_en='Loki',
        year=2021, season=2, episode_start=1, episode_end=6, site_title='洛基 第二季', site_ename='洛基传',
        site_status='全6集·4K原盘DV·更新于 5月前，磁力数=44'
    ),
    FatherMediaMapping(
        dir='tv', father_id='GDrg', target_type='tv', tmdb_id=1399, canonical_cn='权力的游戏',
        canonical_en='Game of Thrones', year=2011, season=1, episode_start=1, episode_end=10, site_title='权力的游戏 第一季',
        site_ename='冰与火之歌：权力的游戏 第一季 / 王座游戏 第一季 / A Song of Ice and Fire: Game of Thrones Season 1',
        site_status='全10集·4K原盘DV·更新于 13天前，磁力数=48'
    ),
    FatherMediaMapping(
        dir='tv', father_id='W8Zr', target_type='tv', tmdb_id=1399, canonical_cn='权力的游戏',
        canonical_en='Game of Thrones', year=2011, season=2, episode_start=1, episode_end=10, site_title='权力的游戏 第二季',
        site_ename='冰与火之歌：权力的游戏 第二季 / 王座游戏 第二季', site_status='全10集·4K原盘DV·更新于 5月前，磁力数=35'
    ),
    FatherMediaMapping(
        dir='tv', father_id='2Rd8', target_type='tv', tmdb_id=1399, canonical_cn='权力的游戏',
        canonical_en='Game of Thrones', year=2011, season=3, episode_start=1, episode_end=10, site_title='权力的游戏 第三季',
        site_ename='冰与火之歌：权力的游戏 第三季 / 王座游戏 第三季 / A Song of Ice and Fire: Game of Thrones Season 3',
        site_status='全10集·4K原盘DV·更新于 5月前，磁力数=36'
    ),
    FatherMediaMapping(
        dir='tv', father_id='a2ZK', target_type='tv', tmdb_id=1399, canonical_cn='权力的游戏',
        canonical_en='Game of Thrones', year=2011, season=4, episode_start=1, episode_end=10, site_title='权力的游戏 第四季',
        site_ename='冰与火之歌：权力的游戏 第四季 / 王座游戏 第四季 / A Song of Ice and Fire: Game of Thrones Season 4',
        site_status='全10集·4K原盘DV·更新于 5月前，磁力数=35'
    ),
    FatherMediaMapping(
        dir='tv', father_id='KDgN', target_type='tv', tmdb_id=1399, canonical_cn='权力的游戏',
        canonical_en='Game of Thrones', year=2011, season=5, episode_start=1, episode_end=10, site_title='权力的游戏 第五季',
        site_ename='冰与火之歌：权力的游戏 第五季 / 王座游戏 第五季 / A Song of Ice and Fire: Game of Thrones Season 5',
        site_status='全10集·4K原盘DV·更新于 4月前，磁力数=34'
    ),
    FatherMediaMapping(
        dir='tv', father_id='9kdy', target_type='tv', tmdb_id=1399, canonical_cn='权力的游戏',
        canonical_en='Game of Thrones', year=2011, season=6, episode_start=1, episode_end=10, site_title='权力的游戏 第六季',
        site_ename='冰与火之歌：权力的游戏 第六季 / 王座游戏 第六季 / A Song of Ice and Fire: Game of Thrones Season 6',
        site_status='全10集·4K原盘DV·更新于 4月前，磁力数=35'
    ),
    FatherMediaMapping(
        dir='tv', father_id='yd5x', target_type='tv', tmdb_id=1399, canonical_cn='权力的游戏',
        canonical_en='Game of Thrones', year=2011, season=7, episode_start=1, episode_end=7, site_title='权力的游戏 第七季',
        site_ename='冰与火之歌：权力的游戏 / 王座游戏 / A Song of Ice and Fire: Game of Thrones',
        site_status='全7集·4K原盘DV·更新于 4月前，磁力数=33'
    ),
    FatherMediaMapping(
        dir='tv', father_id='Vl18', target_type='tv', tmdb_id=1399, canonical_cn='权力的游戏',
        canonical_en='Game of Thrones', year=2011, season=8, episode_start=1, episode_end=6, site_title='权力的游戏 第八季',
        site_ename='冰与火之歌 第八季 / 权游8 / Game of Thrones: The Final Season', site_status='全6集·4K原盘DV·更新于 4月前，磁力数=37'
    ),
    FatherMediaMapping(
        dir='tv', father_id='k466', target_type='tv', tmdb_id=1396, canonical_cn='绝命毒师', canonical_en='Breaking Bad',
        year=2008, season=1, episode_start=1, episode_end=7, site_title='绝命毒师 第一季',
        site_ename='制毒师 第一季 / 致命毒师 第一季 / 崩坏 第一季', site_status='全7集·4K原盘BD·更新于 13天前，磁力数=25'
    ),
    FatherMediaMapping(
        dir='tv', father_id='QVbM', target_type='tv', tmdb_id=1396, canonical_cn='绝命毒师', canonical_en='Breaking Bad',
        year=2008, season=2, episode_start=1, episode_end=13, site_title='绝命毒师 第二季',
        site_ename='致命毒师 第二季 / 制毒师 第二季 / 崩坏 第二季', site_status='全13集·4K原盘BD·更新于 2年前，磁力数=16'
    ),
    FatherMediaMapping(
        dir='tv', father_id='5gBy', target_type='tv', tmdb_id=1396, canonical_cn='绝命毒师', canonical_en='Breaking Bad',
        year=2008, season=3, episode_start=1, episode_end=13, site_title='绝命毒师 第三季',
        site_ename='超越罪恶 第三季 / 致命毒师 第三季 / 制毒师 第三季 / 崩坏 第三季', site_status='全13集·4K原盘BD·更新于 4月前，磁力数=19'
    ),
    FatherMediaMapping(
        dir='tv', father_id='VlbG', target_type='tv', tmdb_id=1396, canonical_cn='绝命毒师', canonical_en='Breaking Bad',
        year=2008, season=4, episode_start=1, episode_end=13, site_title='绝命毒师 第四季',
        site_ename='制毒师 第四季 / 超越罪恶 第四季 / 绝命毒师 第四季', site_status='全13集·4K原盘BD·更新于 3月前，磁力数=17'
    ),
    FatherMediaMapping(
        dir='tv', father_id='wx5d', target_type='tv', tmdb_id=1396, canonical_cn='绝命毒师', canonical_en='Breaking Bad',
        year=2008, season=5, episode_start=1, episode_end=16, site_title='绝命毒师 第五季', site_ename='超越罪恶 第五季 / 制毒师 第五季',
        site_status='全16集·4K原盘BD·更新于 2月前，磁力数=21'
    ),
    FatherMediaMapping(
        dir='tv', father_id='YkrX', target_type='tv', tmdb_id=1418, canonical_cn='生活大爆炸',
        canonical_en='The Big Bang Theory', year=2007, season=1, episode_start=1, episode_end=17,
        site_title='生活大爆炸 第一季', site_ename='天才也性感 / 天才理论传 / 大爆炸理论 / 宅男行不行',
        site_status='全17集·1080P原盘BD·更新于 2月前，磁力数=18'
    ),
    FatherMediaMapping(
        dir='tv', father_id='3Y9l', target_type='tv', tmdb_id=1418, canonical_cn='生活大爆炸',
        canonical_en='The Big Bang Theory', year=2007, season=2, episode_start=1, episode_end=23,
        site_title='生活大爆炸 第二季', site_ename='天才也性感 第二季 / 天才理论传 第二季 / 大爆炸理论 第二季 / 宅男行不行 第二季(台)',
        site_status='全23集·1080P原盘BD·更新于 13天前，磁力数=17'
    ),
    FatherMediaMapping(
        dir='tv', father_id='ND08', target_type='tv', tmdb_id=1418, canonical_cn='生活大爆炸',
        canonical_en='The Big Bang Theory', year=2007, season=3, episode_start=1, episode_end=23,
        site_title='生活大爆炸 第三季', site_ename='天才也性感 第三季 / 天才理论传 第三季 / 大爆炸理论 第三季 / 宅男行不行 第三季(台)',
        site_status='全23集·1080P原盘BD·更新于 1年前，磁力数=16'
    ),
    FatherMediaMapping(
        dir='tv', father_id='6l98', target_type='tv', tmdb_id=1418, canonical_cn='生活大爆炸',
        canonical_en='The Big Bang Theory', year=2007, season=4, episode_start=1, episode_end=24,
        site_title='生活大爆炸 第四季', site_ename='天才也性感 第四季 / 天才理论传 第四季 / 大爆炸理论 第四季 / 宅男行不行 第四季(台)',
        site_status='全24集·1080P原盘BD·更新于 13天前，磁力数=15'
    ),
    FatherMediaMapping(
        dir='tv', father_id='1Z93', target_type='tv', tmdb_id=1418, canonical_cn='生活大爆炸',
        canonical_en='The Big Bang Theory', year=2007, season=5, episode_start=1, episode_end=24,
        site_title='生活大爆炸 第五季', site_ename='天才也性感 第五季 / 天才理论传 第五季 / 大爆炸理论 第五季 / 宅男行不行 第五季(台)',
        site_status='全24集·1080P原盘BD·更新于 1年前，磁力数=15'
    ),
    FatherMediaMapping(
        dir='tv', father_id='rvMk', target_type='tv', tmdb_id=1418, canonical_cn='生活大爆炸',
        canonical_en='The Big Bang Theory', year=2007, season=6, episode_start=1, episode_end=24,
        site_title='生活大爆炸 第六季', site_ename='（空）', site_status='全24集·1080P原盘BD·更新于 1年前，磁力数=17'
    ),
    FatherMediaMapping(
        dir='tv', father_id='7l9x', target_type='tv', tmdb_id=1418, canonical_cn='生活大爆炸',
        canonical_en='The Big Bang Theory', year=2007, season=7, episode_start=1, episode_end=24,
        site_title='生活大爆炸 第七季', site_ename='天才也性感 第七季 / 天才理论传 第七季 / 大爆炸理论 第七季 / 宅男行不行 第七季(台)',
        site_status='全24集·1080P原盘BD·更新于 13天前，磁力数=15'
    ),
    FatherMediaMapping(
        dir='tv', father_id='qZMv', target_type='tv', tmdb_id=1418, canonical_cn='生活大爆炸',
        canonical_en='The Big Bang Theory', year=2007, season=8, episode_start=1, episode_end=24,
        site_title='生活大爆炸 第八季', site_ename='天才也性感 第八季 / 天才理论传 第八季 / 大爆炸理论 第八季 / 宅男行不行 第八季(台)',
        site_status='全24集·1080P原盘BD·更新于 13天前，磁力数=13'
    ),
    FatherMediaMapping(
        dir='tv', father_id='QVR6', target_type='tv', tmdb_id=1418, canonical_cn='生活大爆炸',
        canonical_en='The Big Bang Theory', year=2007, season=9, episode_start=1, episode_end=24,
        site_title='生活大爆炸 第九季', site_ename='（空）', site_status='全24集·1080P原盘BD·更新于 4年前，磁力数=10'
    ),
    FatherMediaMapping(
        dir='tv', father_id='5gXV', target_type='tv', tmdb_id=1418, canonical_cn='生活大爆炸',
        canonical_en='The Big Bang Theory', year=2007, season=10, episode_start=1, episode_end=24,
        site_title='生活大爆炸 第十季', site_ename='（空）', site_status='全24集·1080P原盘BD·更新于 13天前，磁力数=13'
    ),
    FatherMediaMapping(
        dir='tv', father_id='Vl3Y', target_type='tv', tmdb_id=1418, canonical_cn='生活大爆炸',
        canonical_en='The Big Bang Theory', year=2007, season=11, episode_start=1, episode_end=24,
        site_title='生活大爆炸 第十一季', site_ename='（空）', site_status='全24集·4K原盘BD·更新于 2月前，磁力数=15'
    ),
    FatherMediaMapping(
        dir='tv', father_id='wxM5', target_type='tv', tmdb_id=1418, canonical_cn='生活大爆炸',
        canonical_en='The Big Bang Theory', year=2007, season=12, episode_start=1, episode_end=24,
        site_title='生活大爆炸 第十二季', site_ename='（空）', site_status='全24集·1080P原盘BD·更新于 1年前，磁力数=18'
    ),
    FatherMediaMapping(
        dir='tv', father_id='8ppX', target_type='tv', tmdb_id=204541, canonical_cn='三体', canonical_en='Three-Body',
        year=2023, season=1, episode_start=1, episode_end=30, reject_markers=('周年纪念版', '周年纪念'), site_title='三体',
        site_ename='三体(剧版) / Three-Body', site_status='全30集·4KDVHDR·更新于 1年前，磁力数=26'
    ),
    FatherMediaMapping(
        dir='ac', father_id='DJwP', target_type='tv', tmdb_id=97113, canonical_cn='三体', canonical_en='', year=2022,
        season=1, episode_start=1, episode_end=15, extra_title='动画版', site_title='三体',
        site_ename='三体动画版 / 三体Animation', site_status='全15集·4K·更新于 3年前，磁力数=3'
    ),
    FatherMediaMapping(
        dir='tv', father_id='DDdl', target_type='tv', tmdb_id=108545, canonical_cn='', canonical_en='3 Body Problem',
        year=2024, season=1, episode_start=1, episode_end=8, site_title='三体 第一季',
        site_ename='3体 / Three-Body Problem', site_status='全8集·4KDVHDR·更新于 6月前，磁力数=36'
    ),
    FatherMediaMapping(
        dir='tv', father_id='JgMn', target_type='tv', tmdb_id=95842, canonical_cn='庆余年', canonical_en='Joy of Life',
        year=2019, season=1, episode_start=1, episode_end=46, site_title='庆余年 第一季', site_ename='庆余年 / Joy of Life',
        site_status='全46集·4K·更新于 1年前，磁力数=8'
    ),
    FatherMediaMapping(
        dir='tv', father_id='RZZk', target_type='tv', tmdb_id=95842, canonical_cn='庆余年', canonical_en='Joy of Life',
        year=2019, season=2, episode_start=1, episode_end=36, site_title='庆余年 第二季',
        site_ename='庆余年2 / Joy of Life 2', site_status='全36集·4KDV·更新于 1年前，磁力数=21'
    ),
    FatherMediaMapping(
        dir='tv', father_id='pkMP', target_type='tv', tmdb_id=225008, canonical_cn='漫长的季节',
        canonical_en='The Long Season', year=2023, season=1, episode_start=1, episode_end=12, site_title='漫长的季节',
        site_ename='The Long Season / 凛冬之刃', site_status='全12集·4KDV·更新于 1年前，磁力数=23'
    ),
    FatherMediaMapping(
        dir='mv', father_id='jZX6', target_type='movie', tmdb_id=535167, canonical_cn='流浪地球',
        canonical_en='The Wandering Earth', year=2019, reject_markers=('飞跃2020', '2020特别版', '飞跃2020特别版'),
        site_title='流浪地球',
        site_ename='流浪地球：飞跃2020特别版 / The Wandering Earth / The Wandering Earth: Beyond 2020 Special Edition',
        site_status='4K原盘DV·更新于 5月前，磁力数=108'
    ),
    FatherMediaMapping(
        dir='mv', father_id='nKdd', target_type='movie', tmdb_id=842675, canonical_cn='流浪地球2',
        canonical_en='The Wandering Earth 2', year=2023, site_title='流浪地球2',
        site_ename='流浪地球2(3D版) / The Wandering Earth Ⅱ / The Wandering Earth 2 / 《流浪地球》前传',
        site_status='4K原盘DV·更新于 3月前，磁力数=111'
    ),
    FatherMediaMapping(
        dir='mv', father_id='EARM', target_type='movie', tmdb_id=1328632, canonical_cn='流浪地球2：再次冒险', canonical_en='',
        year=2024, extra_title='纪录片', site_title='流浪地球2：再次冒险',
        site_ename='推向星辰：流浪地球2背后的另一场冒险 / 《流浪地球2》纪录片 / Inside the Wandering Earth Ⅱ', site_status='4K·更新于 2年前，磁力数=5'
    ),
    FatherMediaMapping(
        dir='mv', father_id='ZKpM', target_type='movie', tmdb_id=615453, canonical_cn='哪吒之魔童降世',
        canonical_en='Ne Zha', year=2019, site_title='哪吒之魔童降世',
        site_ename='哪吒降世 / Ne Zha / Nezha: Birth of the Demon Child', site_status='4K原盘DV·更新于 9月前，磁力数=110'
    ),
    FatherMediaMapping(
        dir='mv', father_id='xvgB', target_type='movie', tmdb_id=980477, canonical_cn='哪吒之魔童闹海',
        canonical_en='Ne Zha 2', year=2025, site_title='哪吒之魔童闹海', site_ename='哪吒2 / 哪吒2之魔童闹海 / Ne Zha 2',
        site_status='4KDVHDR·更新于 9天前，磁力数=51'
    ),
    FatherMediaMapping(
        dir='mv', father_id='1ov2', target_type='movie', tmdb_id=663558, canonical_cn='新神榜：哪吒重生',
        canonical_en='New Gods Nezha Reborn', year=2021, site_title='新神榜：哪吒重生',
        site_ename='新封神：哪吒重生 / New Gods: Nezha Reborn', site_status='4KDVHDR·更新于 5月前，磁力数=33'
    ),
    FatherMediaMapping(
        dir='mv', father_id='Aj4R', target_type='movie', tmdb_id=74037, canonical_cn='哪吒闹海',
        canonical_en='Nezha Conquers the Dragon King', year=1979, site_title='哪吒闹海',
        site_ename="Prince Nezha's Triumph Against Dragon King / Nezha Conquers the Dragon King",
        site_status='1080PBD·更新于 8月前，磁力数=6'
    ),
    FatherMediaMapping(
        dir='mv', father_id='yYdj', target_type='movie', tmdb_id=187464, canonical_cn='哪吒',
        canonical_en='Na Cha the Great', year=1974, site_title='哪吒', site_ename='Na Cha the Great',
        site_status='1080P·更新于 5年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='mv', father_id='1pWx', target_type='movie', tmdb_id=1322985, canonical_cn='哪吒·魔童归来', canonical_en='',
        year=2024, site_title='哪吒·魔童归来', site_ename='哪吒归来 / Nezha: Demon Child is Back',
        site_status='4KDV·更新于 1年前，磁力数=13'
    ),
    FatherMediaMapping(
        dir='mv', father_id='WvA7', target_type='movie', tmdb_id=1173900, canonical_cn='我是哪吒2之英雄归来', canonical_en='',
        year=2023, site_title='我是哪吒2之英雄归来', site_ename='我是哪吒2之大闹东海 / I am NeZha 2', site_status='4K·更新于 3年前，磁力数=6'
    ),
    FatherMediaMapping(
        dir='mv', father_id='wKBn', target_type='movie', tmdb_id=1066298, canonical_cn='满江红',
        canonical_en='Full River Red', year=2023, site_title='满江红', site_ename='Full River Red',
        site_status='4K原盘DV·更新于 4月前，磁力数=60'
    ),
    FatherMediaMapping(
        dir='tv', father_id='5vqr', target_type='tv', tmdb_id=157281, canonical_cn='满江红-岳飞',
        canonical_en='', year=1992, season=1, episode_start=1, episode_end=6,
        site_title='满江红', site_ename='岳飞传', site_status='全6集·1080P·更新于 2年前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='mv', father_id='yX3p', target_type='movie', tmdb_id=238, canonical_cn='教父',
        canonical_en='The Godfather', year=1972, site_title='教父', site_ename="Mario Puzo's The Godfather",
        site_status='4K原盘DV·更新于 今天，磁力数=102'
    ),
    FatherMediaMapping(
        dir='mv', father_id='Ob4P', target_type='movie', tmdb_id=240, canonical_cn='教父2',
        canonical_en='The Godfather Part II', year=1974, site_title='教父2', site_ename='教父续集(港) / 教父II',
        site_status='4K原盘DV·更新于 17天前，磁力数=88'
    ),
    FatherMediaMapping(
        dir='mv', father_id='n0Kz', target_type='movie', tmdb_id=242, canonical_cn='教父3',
        canonical_en='The Godfather Part III', year=1990, site_title='教父3',
        site_ename='教父第三集 / 教父 III / 马里奥·普佐的教父终章：迈克·柯里昂之死 / Mario Puzo’s The Godfather, Coda: The Death of Michael Corleone',
        site_status='4K原盘DV·更新于 18天前，磁力数=109'
    ),
    FatherMediaMapping(
        dir='mv', father_id='LbBV', target_type='movie', tmdb_id=671, canonical_cn='哈利·波特与魔法石',
        canonical_en="Harry Potter and the Philosopher's Stone", year=2001, site_title='哈利·波特与魔法石',
        site_ename="哈利波特1：神秘的魔法石(港/台) / 哈1 / Harry Potter and the Philosopher's Stone",
        site_status='8K原盘DV·更新于 昨天，磁力数=116'
    ),
    FatherMediaMapping(
        dir='mv', father_id='DKxe', target_type='movie', tmdb_id=672, canonical_cn='哈利·波特与密室',
        canonical_en='Harry Potter and the Chamber of Secrets', year=2002, site_title='哈利·波特与密室',
        site_ename='哈利波特2：消失的密室(港/台) / 哈2', site_status='8K原盘DV·更新于 昨天，磁力数=87'
    ),
    FatherMediaMapping(
        dir='mv', father_id='Kbw1', target_type='movie', tmdb_id=673, canonical_cn='哈利·波特与阿兹卡班的囚徒',
        canonical_en='Harry Potter and the Prisoner of Azkaban', year=2004, site_title='哈利·波特与阿兹卡班的囚徒',
        site_ename='哈利波特3：阿兹卡班的逃犯(港/台) / 哈利·波特与阿兹卡班的逃犯 / 哈3', site_status='8K原盘DV·更新于 昨天，磁力数=86'
    ),
    FatherMediaMapping(
        dir='mv', father_id='6Rod', target_type='movie', tmdb_id=674, canonical_cn='哈利·波特与火焰杯',
        canonical_en='Harry Potter and the Goblet of Fire', year=2005, site_title='哈利·波特与火焰杯',
        site_ename='哈利波特4：火杯的考验(港/台) / 哈利波特：火杯的考验(台) / 哈4', site_status='8K原盘DV·更新于 昨天，磁力数=84'
    ),
    FatherMediaMapping(
        dir='mv', father_id='2Yoz', target_type='movie', tmdb_id=675, canonical_cn='哈利·波特与凤凰社',
        canonical_en='Harry Potter and the Order of the Phoenix', year=2007, site_title='哈利·波特与凤凰社',
        site_ename='哈利波特5：凤凰会的密令(港/台) / 哈5', site_status='8K原盘DV·更新于 昨天，磁力数=83'
    ),
    FatherMediaMapping(
        dir='mv', father_id='1ao5', target_type='movie', tmdb_id=767, canonical_cn='哈利·波特与混血王子',
        canonical_en='Harry Potter and the Half-Blood Prince', year=2009, site_title='哈利·波特与混血王子',
        site_ename='哈利波特6：混血王子的背叛(港/台) / 哈6 / HP and the HBP', site_status='8K原盘DV·更新于 昨天，磁力数=78'
    ),
    FatherMediaMapping(
        dir='mv', father_id='EbEG', target_type='movie', tmdb_id=12444, canonical_cn='哈利·波特与死亡圣器(上)',
        canonical_en='Harry Potter and the Deathly Hallows Part 1', year=2010,
        site_title='哈利·波特与死亡圣器(上)', site_ename='哈利波特7：死神的圣物1(港/台) / 哈利·波特与死圣(上) / 哈7(上)',
        site_status='8K原盘DV·更新于 昨天，磁力数=100'
    ),
    FatherMediaMapping(
        dir='mv', father_id='JYwd', target_type='movie', tmdb_id=12445, canonical_cn='哈利·波特与死亡圣器(下)',
        canonical_en='Harry Potter and the Deathly Hallows Part 2', year=2011,
        site_title='哈利·波特与死亡圣器(下)', site_ename='哈利波特7：死神的圣物2(港/台) / 哈利·波特与死圣(下) / 哈7(下) / 哈利·波特大结局',
        site_status='4K原盘DV·更新于 昨天，磁力数=89'
    ),
    FatherMediaMapping(
        dir='mv', father_id='mXZE', target_type='movie', tmdb_id=120, canonical_cn='指环王1：护戒使者',
        canonical_en='The Lord of the Rings: The Fellowship of the Ring', year=2001, site_title='指环王1：护戒使者',
        site_ename='指环王1：魔戒再现 / 指环王I：护戒使者 / 魔戒首部曲：魔戒现身 / 魔戒1：护戒联盟', site_status='4K原盘DV·更新于 5天前，磁力数=150'
    ),
    FatherMediaMapping(
        dir='mv', father_id='PB7p', target_type='movie', tmdb_id=121, canonical_cn='指环王2：双塔奇兵',
        canonical_en='The Lord of the Rings: The Two Towers', year=2002, site_title='指环王2：双塔奇兵',
        site_ename='魔戒二部曲：双城奇谋 / 指环王II：双塔 / 魔戒2：双塔奇谋', site_status='4K原盘DV·更新于 昨天，磁力数=111'
    ),
    FatherMediaMapping(
        dir='mv', father_id='7rgm', target_type='movie', tmdb_id=122, canonical_cn='指环王3：王者无敌',
        canonical_en='The Lord of the Rings: The Return of the King', year=2003, site_title='指环王3：王者无敌',
        site_ename='魔戒三部曲：王者再临(台/港) / 指环王III：王者无敌 / 魔戒3：王者归来 / 指环王3：国王归来 / 指环王3：皇上回宫(豆友译名)',
        site_status='4K原盘DV·更新于 今天，磁力数=120'
    ),
    FatherMediaMapping(
        dir='mv', father_id='G58Z', target_type='movie', tmdb_id=123, canonical_cn='指环王',
        canonical_en='The Lord of the Rings', year=1978, site_title='指环王', site_ename='魔戒动画版',
        site_status='1080PBD·更新于 2月前，磁力数=12'
    ),
    FatherMediaMapping(
        dir='mv', father_id='nVjg', target_type='movie', tmdb_id=839033, canonical_cn='指环王：洛汗之战', canonical_en='',
        year=2024, site_title='指环王：洛汗之战', site_ename='魔戒：洛汗人之战(港/台) / 魔戒：罗翰人之战 / 指环王：罗翰人之战 / 指环王：洛希尔人的战争',
        site_status='4K原盘DV·更新于 10天前，磁力数=69'
    ),
    FatherMediaMapping(
        dir='mv', father_id='p95Z', target_type='movie', tmdb_id=49051, canonical_cn='霍比特人1：意外之旅',
        canonical_en='The Hobbit: An Unexpected Journey', year=2012, site_title='霍比特人1：意外之旅',
        site_ename='哈比人：不思议之旅(港) / 哈比人：意外旅程(台) / The Hobbit: Part 1 / 指环王前传：霍比特人(上)',
        site_status='4K原盘DV·更新于 今天，磁力数=135'
    ),
    FatherMediaMapping(
        dir='mv', father_id='5aWP', target_type='movie', tmdb_id=57158, canonical_cn='霍比特人2：史矛革之战',
        canonical_en='The Hobbit: The Desolation of Smaug', year=2013, site_title='霍比特人2：史矛革之战',
        site_ename='霍比特人2：史矛革荒漠 / 哈比人：荒谷魔龙(港) / 哈比人：荒谷恶龙(台) / 霍比特人2：斯毛戈荒漠 / 指环王前传：霍比特人(中) / The Hobbit: Part 2',
        site_status='4K原盘DV·更新于 5天前，磁力数=136'
    ),
    FatherMediaMapping(
        dir='mv', father_id='xdMB', target_type='movie', tmdb_id=122917, canonical_cn='霍比特人3：五军之战',
        canonical_en='The Hobbit: The Battle of the Five Armies', year=2014, site_title='霍比特人3：五军之战',
        site_ename='哈比人：五军之战(港/台) / 哈比人：奇境再返(台) / 哈比人：汗血回归 / 指环王前传：霍比特人(下) / 霍比特人3：去而复返 / There and Back Again',
        site_status='4K原盘DV·更新于 5天前，磁力数=153'
    ),
    FatherMediaMapping(
        dir='mv', father_id='98jp', target_type='movie', tmdb_id=24428, canonical_cn='复仇者联盟',
        canonical_en='The Avengers', year=2012, site_title='复仇者联盟', site_ename='复仇者 / 复联 / 妇联(豆友译名)',
        site_status='4K原盘DV·更新于 18天前，磁力数=133'
    ),
    FatherMediaMapping(
        dir='mv', father_id='m3vj', target_type='movie', tmdb_id=99861, canonical_cn='复仇者联盟2：奥创纪元',
        canonical_en='Avengers: Age of Ultron', year=2015, site_title='复仇者联盟2：奥创纪元',
        site_ename='复仇者联盟2 / 复仇者联盟：奥创时代 / 复仇者联盟：奥创年代 / 复联2 / 妇联2(豆友译名) / Marvel Avengers: Age of Ultron / The Avengers 2 / After Party',
        site_status='4K原盘DV·更新于 29天前，磁力数=135'
    ),
    FatherMediaMapping(
        dir='mv', father_id='7rJb', target_type='movie', tmdb_id=299536, canonical_cn='复仇者联盟3：无限战争',
        canonical_en='Avengers: Infinity War', year=2018, site_title='复仇者联盟3：无限战争',
        site_ename='复仇者联盟3：无限之战(港) / 复仇者联盟：无限之战(台) / 复仇者联盟3：无尽之战 / 复联3 / 妇联3(豆友译名) / 复仇者联盟3：灭霸传(豆友译名) / Avengers: Infinity War - Part I / The Avengers 3: Part 1',
        site_status='4K原盘DV·更新于 16天前，磁力数=218'
    ),
    FatherMediaMapping(
        dir='mv', father_id='kgyZ', target_type='movie', tmdb_id=299534, canonical_cn='复仇者联盟4：终局之战',
        canonical_en='Avengers: Endgame', year=2019, site_title='复仇者联盟4：终局之战',
        site_ename='复仇者联盟3：无尽之战(下) / 复联4 / Avengers: Infinity War - Part II / The Avengers 3: Part 2 / The Avengers 4: Endgame / AVG4',
        site_status='4K原盘DV·更新于 昨天，磁力数=317'
    ),
    FatherMediaMapping(
        dir='mv', father_id='0xrEa', target_type='movie', tmdb_id=1003596, canonical_cn='复仇者联盟5',
        canonical_en='Avengers Doomsday', year=2026, site_title='复仇者联盟5',
        site_ename='复仇者联盟5：毁灭之日 / 复仇者联盟5：末日降临(港) / 复仇者联盟：末日崛起(台) / 复仇者联盟5：毁灭日 / 复联5 / 复仇者联盟5：征服王朝 / 复仇者联盟5：康之王朝 / Avengers: The Kang Dynasty / Avengers 5',
        site_status='预告·更新于 6天前，磁力数=1'
    ),
    FatherMediaMapping(
        dir='mv', father_id='PdaD', target_type='movie', tmdb_id=872585, canonical_cn='奥本海默',
        canonical_en='Oppenheimer', year=2023, site_title='奥本海默', site_ename='（空）',
        site_status='4K原盘DV·更新于 14天前，磁力数=155'
    ),
)

FATHER_MEDIA_MAP: Dict[Tuple[str, str], FatherMediaMapping] = {
    item.key: item for item in _RAW_MAPPINGS
}
FATHER_MEDIA_MAP_LOWER: Dict[Tuple[str, str], FatherMediaMapping] = {
    (item.dir.lower(), item.father_id.lower()): item for item in _RAW_MAPPINGS
}


def lookup_father_mapping(dir_value: str, father_id: object) -> Optional[FatherMediaMapping]:
    """按 (dir, id) 精确查找显式映射；未命中返回 None。"""
    d = str(dir_value or "").strip().lower()
    fid = str(father_id or "").strip()
    if not d or not fid:
        return None
    found = FATHER_MEDIA_MAP.get((d, fid))
    if found is not None:
        return found
    return FATHER_MEDIA_MAP_LOWER.get((d, fid.lower()))


ALL_FATHER_MAPPINGS: Tuple[FatherMediaMapping, ...] = _RAW_MAPPINGS

__all__ = ["ALL_FATHER_MAPPINGS", "FATHER_MEDIA_MAP", "FatherMediaMapping", "lookup_father_mapping"]
