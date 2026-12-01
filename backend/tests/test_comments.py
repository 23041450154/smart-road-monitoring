def _login(client, email: str, password: str) -> str:
    res = client.post("/api/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def test_guest_comment_create_validation_and_listing(client):
    # Guest without name should be rejected
    bad = client.post(
        "/api/comments",
        json={"camera_id": 1, "content": "Macet di depan Charitas"},
    )
    assert bad.status_code == 422

    # Guest camera comment
    cam_res = client.post(
        "/api/comments",
        json={
            "camera_id": 1,
            "author_name": "Rizky Tamu",
            "content": "Lancar terkendali pagi ini.",
            "condition_tag": "LANCAR",
        },
    )
    assert cam_res.status_code == 201, cam_res.text
    cam_data = cam_res.json()
    assert cam_data["camera_id"] == 1
    assert cam_data["author_name"] == "Rizky Tamu"
    assert cam_data["author_role"] == "guest"
    assert cam_data["is_verified_user"] is False
    assert cam_data["condition_tag"] == "LANCAR"

    # Guest general city comment (camera_id=None)
    city_res = client.post(
        "/api/comments",
        json={
            "author_name": "Dina",
            "content": "Ada genangan ringan dekat simpang.",
            "condition_tag": "BANJIR",
        },
    )
    assert city_res.status_code == 201, city_res.text
    assert city_res.json()["camera_id"] is None

    # Filter by camera_id=1 only returns camera 1 comments
    filtered = client.get("/api/comments?camera_id=1").json()
    assert any(item["id"] == cam_data["id"] for item in filtered)
    assert all(item["camera_id"] == 1 for item in filtered)

    # Unfiltered returns both
    all_items = client.get("/api/comments").json()
    ids = {item["id"] for item in all_items}
    assert cam_data["id"] in ids
    assert city_res.json()["id"] in ids


def test_authenticated_comment_and_delete_permissions(client):
    user_token = _login(client, "demo@example.local", "demo123")
    admin_token = _login(client, "admin@naufal.me", "Garena123")

    # Register another user to verify non-owner delete gets 403
    reg = client.post(
        "/api/auth/register",
        json={
            "name": "Warga Lain",
            "email": "wargalain@example.com",
            "password": "password123",
        },
    )
    assert reg.status_code == 201, reg.text
    other_token = reg.json()["access_token"]

    # Logged-in user comment uses account name and marks verified
    created = client.post(
        "/api/comments",
        headers={"Authorization": f"Bearer {user_token}"},
        json={
            "camera_id": 2,
            "author_name": "Ignored Name",
            "content": "Antrean lampu merah cepat terurai.",
            "condition_tag": "PADAT",
        },
    )
    assert created.status_code == 201, created.text
    c_data = created.json()
    assert c_data["author_name"] == "Pengguna Demo"
    assert c_data["is_verified_user"] is True
    assert c_data["user_id"] is not None

    # Unauthenticated delete -> 401
    assert client.delete(f"/api/comments/{c_data['id']}").status_code == 401

    # Non-owner user delete -> 403
    assert (
        client.delete(
            f"/api/comments/{c_data['id']}",
            headers={"Authorization": f"Bearer {other_token}"},
        ).status_code
        == 403
    )

    # Owner delete -> 204
    assert (
        client.delete(
            f"/api/comments/{c_data['id']}",
            headers={"Authorization": f"Bearer {user_token}"},
        ).status_code
        == 204
    )

    # Admin can delete any comment (including guest comment)
    guest_c = client.post(
        "/api/comments",
        json={"author_name": "Tamu", "content": "Komentar untuk dihapus admin."},
    ).json()
    assert (
        client.delete(
            f"/api/comments/{guest_c['id']}",
            headers={"Authorization": f"Bearer {admin_token}"},
        ).status_code
        == 204
    )
