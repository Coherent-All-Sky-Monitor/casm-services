import pytest


@pytest.fixture(scope="session")
def layout_csv(tmp_path_factory):
    path = tmp_path_factory.mktemp("array") / "layout.csv"
    with path.open("w") as f:
        f.write("antenna_id,snap_id,adc,packet_index,x_m,y_m,z_m,functional,include_in_beamforming\n")
        for i in range(16):
            f.write(f"{i+1},{i//12},{i%12},{i},{3*(i%4)},{5*(i//4)},0,1,1\n")
    return str(path)
