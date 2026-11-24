from tcm_api.container import Container
from tcm_api.deps import Doctor, current_doctor


def test_container_builds_store_and_db(tmp_path, fake_repo) -> None:
    container = Container.build_for_tests(repo=fake_repo, data_dir=tmp_path)

    assert container.store is not None
    assert container.db.schema_version() == 1
    assert container.llm is None
    assert container.store.get("s1").values()["inference"].stage == "created"
    container.close()


def test_doctor_seam_has_fixed_identity() -> None:
    doctor = current_doctor()
    assert isinstance(doctor, Doctor)
    assert doctor.id == "doctor-demo"
