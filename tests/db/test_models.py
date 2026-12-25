"""SQLModel 表约束: 唯一性由 SQLite 强制, 不经 Repository."""

from collections.abc import Callable

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine

from amane.db.models import MediaFile, MediaFileStatus, Metadata
from amane.utils.path import path_key


@pytest.fixture
def engine():
    engine = create_engine("sqlite://", echo=False)
    SQLModel.metadata.create_all(engine)
    with engine.connect() as conn:
        yield conn
    engine.dispose()


@pytest.fixture
def session(engine):
    with Session(engine) as session:
        yield session


class TestMediaFile:
    def test_path_key_is_required(self, session: Session) -> None:
        """path_key 是 path 的投影, 不允许空默认值掩盖漏写 (watcher 会静默查不到)."""
        missing = MediaFile(path="/media/video/MIDV-123.mp4", library_id=1)  # pyright: ignore[reportCallIssue]
        session.add(missing)
        with pytest.raises(IntegrityError, match="path_key"):
            session.commit()

    def test_path_is_unique(self, session: Session):
        media1 = MediaFile(
            path="/media/video/MIDV-123.mp4",
            path_key=path_key("/media/video/MIDV-123.mp4"),
            library_id=1,
            status=MediaFileStatus.PENDING,
        )
        media2 = MediaFile(
            path="/media/video/MIDV-123.mp4",
            path_key=path_key("/media/video/MIDV-123.mp4"),
            library_id=1,
            status=MediaFileStatus.PENDING,
        )
        session.add(media1)
        session.commit()
        session.add(media2)
        with pytest.raises(IntegrityError):
            session.commit()


class TestMetadata:
    def test_number_is_unique(self, session: Session):
        m1 = Metadata(number="MIDV-123")
        m2 = Metadata(number="MIDV-123")
        session.add(m1)
        session.commit()
        session.add(m2)
        with pytest.raises(IntegrityError):
            session.commit()

    @pytest.mark.parametrize(
        ("selected", "expected"),
        [
            pytest.param(["/api/resources/b"], ["/api/resources/b"], id="explicit"),
            pytest.param([], [], id="explicitly-none"),
            pytest.param(None, ["d/1", "/api/resources/a"], id="unset-falls-back"),
        ],
    )
    def test_extrafanart_selected_overrides_sources(self, selected, expected):
        """精选列有值时只展示精选; 未设置 (None) 才回落到站点首桶 + 本地桶."""
        meta = Metadata(
            number="SSNI-520",
            extrafanart_urls={"dmm": ["d/1"], "upload": ["/api/resources/a"]},
            extrafanart_selected=selected,
        )

        assert meta.extrafanart == expected

    def test_extrafanart_appends_upload_bucket(self):
        """本地上传的剧照不在首个站点桶里, 详情展示要把它接在站点桶之后."""
        meta = Metadata(
            number="SSNI-520",
            extrafanart_urls={"dmm": ["d/1"], "javdb": ["j/1"], "upload": ["/api/resources/a", "/api/resources/b"]},
        )

        assert meta.extrafanart == ["d/1", "/api/resources/a", "/api/resources/b"]


class TestMediaFileHasSubtitle:
    """`MediaFile.has_subtitle` 是实例专属属性: 类属性上的比较与真值判断必须报错.

    否则该名字写进 SQL 表达式会静默编译出 ``WHERE false``, 返回空集.
    """

    @pytest.mark.parametrize(
        "misuse",
        [
            pytest.param(lambda: MediaFile.has_subtitle == True, id="eq-true"),  # noqa: E712
            pytest.param(lambda: MediaFile.has_subtitle == False, id="eq-false"),  # noqa: E712
            pytest.param(lambda: MediaFile.has_subtitle != True, id="ne-true"),  # noqa: E712
            pytest.param(lambda: not MediaFile.has_subtitle, id="bool"),
        ],
    )
    def test_class_level_use_raises(self, misuse: Callable[[], object]):
        with pytest.raises(TypeError, match="SQL 判定请用 has_subtitle_predicate"):
            misuse()

    @pytest.mark.parametrize(
        ("in_name", "external", "expected"),
        [(True, False, True), (False, True, True), (False, False, False)],
    )
    def test_instance_use_returns_union(self, in_name: bool, external: bool, expected: bool):
        media = MediaFile(
            path="/v/MIDV-001.mp4",
            path_key=path_key("/v/MIDV-001.mp4"),
            library_id=1,
            has_subtitle_in_name=in_name,
            has_external_subtitle=external,
        )
        assert media.has_subtitle is expected
