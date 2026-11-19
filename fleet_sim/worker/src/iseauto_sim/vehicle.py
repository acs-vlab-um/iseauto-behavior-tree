"""iseAuto shuttle as a dedicated MetaDrive vehicle type.

Previous work patched ``DefaultVehicle`` inside the MetaDrive sources. That also
changes ``TrafficDefaultVehicle`` (a subclass) and the "default" entry used by
``random_vehicle_type``, so traffic cars inherited the shuttle's geometry.

Here the shuttle is a separate class, registered at runtime under the
``"iseauto"`` model name. MetaDrive itself stays untouched. Select it with::

    config = {"vehicle_config": {"vehicle_model": ISEAUTO_MODEL}}
"""
from metadrive.component.pg_space import ParameterSpace, VehicleParameterSpace
from metadrive.component.vehicle import vehicle_type as _vt
from metadrive.component.vehicle.base_vehicle import BaseVehicle

ISEAUTO_MODEL = "iseauto"

# Empty mass of the real vehicle (kg) and conventional passenger mass (kg).
EMPTY_MASS_KG = 1250
PASSENGER_MASS_KG = 75
MAX_PASSENGERS = 6


class IseAutoVehicle(BaseVehicle):
    """TalTech iseAuto last-mile shuttle (parameters from the reference integration)."""

    PARAMETER_SPACE = ParameterSpace(VehicleParameterSpace.DEFAULT_VEHICLE)
    TIRE_RADIUS = 0.30
    TIRE_WIDTH = 0.17
    LATERAL_TIRE_TO_CENTER = 0.68  # track width 1.36 m
    FRONT_WHEELBASE = 1.275
    REAR_WHEELBASE = 1.275  # wheelbase 2.55 m
    # asset path, scale, offset, HPR (model exported facing backwards -> 180 deg heading)
    path = ("iseauto/vehicle.gltf", (1, 1, 1), (0, -1.25, 0.27), (180, 0, 0))

    DEFAULT_LENGTH = 3.6  # meters
    DEFAULT_WIDTH = 1.5  # meters
    DEFAULT_HEIGHT = 2.4  # meters

    @property
    def LENGTH(self):
        return self.DEFAULT_LENGTH

    @property
    def WIDTH(self):
        return self.DEFAULT_WIDTH

    @property
    def HEIGHT(self):
        return self.DEFAULT_HEIGHT

    @property
    def MASS(self):
        # MetaDrive sets the rigid-body mass from MASS when the chassis is built and ignores
        # vehicle_config["mass"] (which only feeds get_dynamics_parameters). Reading the config here,
        # as upstream VaryingDynamicsVehicle does, makes the passenger load reach the physics.
        mass = self.config["mass"] if self.config is not None else None
        return float(mass) if mass is not None else float(EMPTY_MASS_KG)


def mass_for_passengers(passengers: int) -> float:
    """Total mass with ``passengers`` on board (formula used in the Terrenzi thesis)."""
    if not 0 <= passengers <= MAX_PASSENGERS:
        raise ValueError(f"passengers must be in [0, {MAX_PASSENGERS}], got {passengers}")
    return EMPTY_MASS_KG + passengers * PASSENGER_MASS_KG


def register() -> None:
    """Make ``"iseauto"`` a valid ``vehicle_model``. Safe to call more than once."""
    _vt.vehicle_type[ISEAUTO_MODEL] = IseAutoVehicle
    _vt.vehicle_class_to_type[IseAutoVehicle] = ISEAUTO_MODEL
