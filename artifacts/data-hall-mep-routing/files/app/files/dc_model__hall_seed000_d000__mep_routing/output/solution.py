#!/usr/bin/env python3
import sys
import os
import ifcopenshell

def create_model(filename="output/model.ifc"):
    model = ifcopenshell.file(schema="IFC4")
    project = model.create_entity("IfcProject", GlobalId=ifcopenshell.guid.new(), Name="Data Hall MEP Project")
    
    # Geometric representation context
    ctx = model.create_entity("IfcGeometricRepresentationContext", ContextIdentifier="Model", ContextType="Model", CoordinateSpaceDimension=3, Precision=1.0, WorldCoordinateSystem=model.create_entity("IfcAxis2Placement3D", Location=model.create_entity("IfcCartesianPoint", Coordinates=(0.0, 0.0, 0.0))))
    
    # Units
    unit_assign = model.create_entity("IfcUnitAssignment", Units=[
        model.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Prefix="MILLI", Name="METRE"),
        model.create_entity("IfcSIUnit", UnitType="PLANEANGLEUNIT", Name="RADIAN")
    ])
    project.UnitsInContext = unit_assign
    
    # Spatial structure: Site -> Building -> Storey
    site = model.create_entity("IfcSite", GlobalId=ifcopenshell.guid.new(), Name="Site")
    building = model.create_entity("IfcBuilding", GlobalId=ifcopenshell.guid.new(), Name="Data Hall Building")
    storey = model.create_entity("IfcBuildingStorey", GlobalId=ifcopenshell.guid.new(), Name="Data Hall Storey", Elevation=0.0)
    
    rel_spatial1 = model.create_entity("IfcRelAggregates", GlobalId=ifcopenshell.guid.new(), RelatingObject=project, RelatedObjects=[site])
    rel_spatial2 = model.create_entity("IfcRelAggregates", GlobalId=ifcopenshell.guid.new(), RelatingObject=site, RelatedObjects=[building])
    rel_spatial3 = model.create_entity("IfcRelAggregates", GlobalId=ifcopenshell.guid.new(), RelatingObject=building, RelatedObjects=[storey])
    
    # Racks (128 cabinets)
    racks = []
    for r in range(8):
        for c in range(16):
            rack = model.create_entity("IfcFurniture", GlobalId=ifcopenshell.guid.new(), Name=f"Rack_R{r+1}_C{c+1}", ObjectType="Rack")
            racks.append(rack)
            
    rel_contained = model.create_entity("IfcRelContainedInSpatialStructure", GlobalId=ifcopenshell.guid.new(), RelatingStructure=storey, RelatedElements=racks)
    
    model.write(filename)
    print("Successfully generated IFC model at", filename)

if __name__ == "__main__":
    out_path = sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc"
    create_model(out_path)
