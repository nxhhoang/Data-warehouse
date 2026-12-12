"""Tests for role-based dashboard navigation."""

import pytest

from src.dashboard.roles import (NAV_SECTIONS, PAGE_URLS, ROLE_OPTIONS, allowed_paths,
                                 first_page, nav_sections)


def test_all_mode_keeps_all_pages_in_order():
    assert allowed_paths("all") == PAGE_URLS


def test_cmo_gets_executive_pages_without_specialist_funnel():
    paths = allowed_paths("cmo")
    assert paths[0] == "tong-quan"
    assert "so-sanh" in paths
    assert "chat-luong-kenh" in paths
    assert "mo-phong" in paths
    assert "pheu" not in paths


def test_manager_gets_operations_pages():
    paths = allowed_paths("manager")
    assert "so-sanh" in paths
    assert "chat-luong-kenh" in paths
    assert "chi-tiet" in paths
    assert "canh-bao" in paths
    assert "mo-phong" in paths
    assert "tong-quan" not in paths


def test_specialist_gets_funnel_segment_and_trace():
    assert allowed_paths("specialist") == (
        "pheu", "chi-tiet", "phan-khuc", "goi-y", "truy-vet")
    assert first_page("specialist") == "pheu"


@pytest.mark.parametrize("role", ROLE_OPTIONS)
def test_every_role_sees_the_recommended_actions(role):
    assert "goi-y" in allowed_paths(role)


def test_unknown_role_is_rejected():
    with pytest.raises(ValueError, match="Unknown management role"):
        allowed_paths("intern")


def test_nav_sections_cover_every_page_once_in_order():
    grouped = tuple(path for _, paths in NAV_SECTIONS for path in paths)
    assert grouped == PAGE_URLS


@pytest.mark.parametrize("role", ROLE_OPTIONS)
def test_nav_sections_follow_the_role_and_drop_empty_groups(role):
    sections = nav_sections(role)
    assert tuple(path for _, paths in sections for path in paths) == allowed_paths(role)
    assert all(paths for _, paths in sections)


def test_specialist_sees_no_overview_group():
    headings = [heading for heading, _ in nav_sections("specialist")]
    assert headings == ["Phân tích", "Theo dõi & kế hoạch", "Kiểm chứng"]
