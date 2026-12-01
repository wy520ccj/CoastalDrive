"""有限实体接触的末状态、虚功、自旋对称与初值微小运动精度。"""

import numpy as np
import pytest
from panda3d.bullet import BulletBoxShape, BulletPlaneShape, BulletRigidBodyNode, BulletWorld
from panda3d.core import BitMask32, TransformState, Vec3

from radial_geometry import RadialRoads
from unsprung_contact_geometry import FiniteRadialContact
from unsprung_drivetrain import drivetrain_ports
from unsprung_dynamics import assemble_unsprung, partition_vehicle
from vehicle_designs import REFERENCE_DESIGN


def contact_case():
    config = REFERENCE_DESIGN
    world,body = BulletWorld(),BulletRigidBodyNode("query-body")
    ground = BulletRigidBodyNode("ground")
    ground.addShape(BulletPlaneShape(Vec3(0,0,1),0))
    ground.setIntoCollideMask(BitMask32.bit(0));world.attachRigidBody(ground)
    bump = BulletRigidBodyNode("bump")
    shape = BulletBoxShape(Vec3(.24,.45,.005));shape.setMargin(0.)
    bump.addShape(shape);bump.setTransform(TransformState.makePos(Vec3(-.84,.45,.005)))
    bump.setIntoCollideMask(BitMask32.bit(0));world.attachRigidBody(bump)
    nominal = ((-.84,1.1,-.3),(.84,1.1,-.3),(-.84,-1.1,-.3),(.84,-1.1,-.3))
    mass = partition_vehicle(config.mass,np.diag(config.body_inertia),(40.,)*4,nominal)
    mechanical = assemble_unsprung(mass,np.eye(3),np.zeros(4),((0.,0.,1.),)*4,np.zeros(10))
    centers = mechanical.wheel_arms+np.array((0.,-.088-1.1,.315-mechanical.wheel_arms[0,2]))
    axes = np.tile((1.,0.,0.),(4,1))
    hardware = drivetrain_ports(mechanical,axes,(0.,1.,0.),(0.,1.,0.),((0.,1.,0.),)*3,0.,config)
    roads = RadialRoads(world,body,config)
    context = FiniteRadialContact(roads,hardware,centers,np.eye(3),axes,np.zeros((4,3)),
                                 np.zeros((4,3)),np.zeros(4),1/240,config,lambda x,y:True)
    return world,ground,bump,context


def test_new_finite_feature_participates_before_world_step_and_has_exact_normal_virtual_work():
    world,ground,bump,context = contact_case()
    try:
        velocity = np.zeros(16);velocity[1]=5.
        result = context.evaluate(velocity)
        assert context.initial.hits[0].node==ground
        assert result.geometry.hits[0].node==bump
        assert result.geometry.deflection[0]>context.initial.deflection[0]+.002
        predicted_work = -context.dt*result.scale*(result.contacts.normal@velocity+result.contacts.steering_velocity[:,2])
        assert predicted_work==pytest.approx(result.geometry.deflection-context.initial.deflection,abs=1e-10)
        assert np.array_equal(result.contacts.normal[:,10:],np.zeros((4,6)))
        assert np.linalg.norm(result.contacts.normal[:,:3],axis=1)==pytest.approx(np.ones(4),abs=1e-12)
        assert world.getNumRigidBodies()==2 and world.getNumConstraints()==0
    finally:
        world.removeRigidBody(bump);world.removeRigidBody(ground)


def test_finite_normal_geometry_is_not_changed_by_rotor_speeds():
    world,ground,bump,context = contact_case()
    try:
        velocity = np.zeros(16);velocity[1]=5.
        result = context.evaluate(velocity)
        changed = velocity.copy();changed[10:]=(100.,200.,30.,40.,50.,60.)
        assert context.evaluate(changed) is result
    finally:
        world.removeRigidBody(bump);world.removeRigidBody(ground)


def test_native_guide_bias_moves_real_predicted_contact_and_keeps_separate_virtual_work():
    world,ground,bump,context = contact_case()
    try:
        context.wheel_velocity_bias = np.array(((.01,-.02,.003),)*4)
        velocity = np.zeros(16);velocity[1]=5.;velocity[3:6]=(.1,-.2,.3)
        result = context.evaluate(velocity)
        surface = (result.contacts.normal@velocity+result.contacts.steering_velocity[:,2]
                   +result.contacts.guide_velocity[:,2])
        assert -context.dt*result.scale*surface==pytest.approx(
            result.geometry.deflection-context.initial.deflection,abs=1e-10)
        assert result.contacts.steering_velocity[:,2]==pytest.approx(np.zeros(4),abs=1e-15)
        assert result.geometry.hits[0].node==bump
    finally:
        world.removeRigidBody(bump);world.removeRigidBody(ground)


@pytest.mark.parametrize("vertical",[-1e-5,-1e-8,-1e-11,0.,1e-11,1e-8,1e-5])
def test_same_plane_small_motion_keeps_analytic_pressure_gradient_without_cancellation(vertical):
    world,ground,bump,context = contact_case()
    try:
        velocity = np.zeros(16);velocity[2]=vertical
        result = context.evaluate(velocity)
        assert result.contacts.normal[:,2]==pytest.approx(np.ones(4),abs=1e-12)
        assert result.scale==pytest.approx(np.ones(4),abs=1e-12)
        assert result.contacts.normal[:,[0,1]].max()==0.
    finally:
        world.removeRigidBody(bump);world.removeRigidBody(ground)


def test_tagged_rotated_slabs_keep_exact_witnesses_and_skip_distant_boxes(monkeypatch):
    from radial_geometry import RadialSurface

    world, ground, bump, context = contact_case()
    bump.setPythonTag("y_span", (0.0, 0.9))
    bump.setTransform(TransformState.makePosHpr(Vec3(-0.84, 0.45, 0.005), Vec3(0.0, 1.5, 0.0)))
    distant = BulletRigidBodyNode("distant-shoulder")
    shape = BulletBoxShape(Vec3(0.24, 0.45, 0.005))
    shape.setMargin(0.0)
    distant.addShape(shape)
    distant.setTransform(TransformState.makePos(Vec3(3.0, 0.45, 0.005)))
    distant.setPythonTag("y_span", (0.0, 0.9))
    distant.setIntoCollideMask(BitMask32.bit(0))
    world.attachRigidBody(distant)
    try:
        roads = RadialRoads(world, BulletRigidBodyNode("query"), REFERENCE_DESIGN)
        assert roads.box_bounds is not None
        queried = []
        original = RadialSurface.query

        def count(surface, *args):
            queried.append(surface.body)
            yield from original(surface, *args)

        monkeypatch.setattr(RadialSurface, "query", count)
        centers = context.centers.copy()
        centers[0, 1] = 0.15
        axes = np.tile((1.0, 0.0, 0.0), (4, 1))
        up = np.array((0.0, 0.0, 1.0))
        actual = roads.query(centers, up, axes)
        assert distant not in queried
        roads.box_bounds = None
        reference = roads.query(centers, up, axes)
        assert distant in queried
        assert actual.hits == reference.hits
        for field in ("deflection", "offsets", "normals", "tangents", "laterals", "normal_offsets"):
            assert getattr(actual, field).tobytes() == getattr(reference, field).tobytes()
    finally:
        world.removeRigidBody(distant)
        world.removeRigidBody(bump)
        world.removeRigidBody(ground)


def test_cached_radial_frames_follow_an_updated_real_transform():
    from suspension_contacts import static_support_shapes

    world, ground, bump, context = contact_case()
    try:
        body = BulletRigidBodyNode("query")
        packet = static_support_shapes(world, body, BitMask32.bit(0), cache={}, packet_cache={})
        first = RadialRoads(world, body, REFERENCE_DESIGN, packet)
        again = RadialRoads(world, body, REFERENCE_DESIGN, packet)
        assert all(a is b for a, b in zip(first.surfaces, again.surfaces, strict=True))

        bump.setTransform(TransformState.makePosHpr(Vec3(-0.82, 0.3, 0.01), Vec3(0.0, 2.0, 0.0)))
        updated = RadialRoads(world, body, REFERENCE_DESIGN, packet)
        fresh = RadialRoads(world, body, REFERENCE_DESIGN)
        up = np.array((0., 0., 1.))
        axes = np.tile((1., 0., 0.), (4, 1))
        reused = updated.query(context.centers, up, axes)
        reference = fresh.query(context.centers, up, axes)
        assert reused.hits == reference.hits
        assert reused.deflection.tobytes() == reference.deflection.tobytes()
        assert reused.normals.tobytes() == reference.normals.tobytes()
        assert reused.offsets.tobytes() == reference.offsets.tobytes()
    finally:
        world.removeRigidBody(bump)
        world.removeRigidBody(ground)
