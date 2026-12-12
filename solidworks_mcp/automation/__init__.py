"""
SolidWorks Automation Package
-----------------------------
Complete automation class combining all operations.
"""

from .base import SolidWorksAutomation as _BaseAutomation
from .documents import DocumentOperations
from .sketches import SketchOperations
from .features import FeatureOperations
from .extended import ExtendedOperations
from .partdrawing import PartDrawingOperations
from .drawing import DrawingOperations
from .viewcapture import ViewCaptureOperations
from .checks import InspectOperations
from .holes import HoleWizardOperations
from .selection import SelectionOperations
from .modeltools import ModelToolsOperations
from .sketchdefine import SketchDefineOperations
from .weldments import WeldmentOperations
from .dfm import DFMOperations
from .asmdrawing import AssemblyDrawingOperations
from .fasteners import FastenerOperations
from .advanced import AdvancedFeatureOperations
from .annotations import DrawingAnnotationOperations
from .modeling2 import ModelingOperations2
from .drawings2 import DrawingOperations2
from .geometry import GeometryOperations
from .polish import PolishOperations
from .batch5 import Batch5Operations
from .batch6 import Batch6Operations
from .batch7 import Batch7Operations
from .batch8 import Batch8Operations
from .batch9 import Batch9Operations
from .drawcheck import DrawingCheckOperations
from .layoutplan import LayoutPlanOperations
from .specops import SpecOperations


class SolidWorksAutomation(_BaseAutomation, DocumentOperations, 
                           SketchOperations, FeatureOperations, ExtendedOperations,
                           PartDrawingOperations, DrawingOperations, ViewCaptureOperations, InspectOperations, HoleWizardOperations,
                           SelectionOperations, ModelToolsOperations, SketchDefineOperations,
                           WeldmentOperations, DFMOperations, AssemblyDrawingOperations,
                           FastenerOperations, AdvancedFeatureOperations, DrawingAnnotationOperations,
                           ModelingOperations2, DrawingOperations2,
                           GeometryOperations, PolishOperations, Batch5Operations,
                           Batch6Operations, Batch7Operations, Batch8Operations, Batch9Operations,
                           DrawingCheckOperations, LayoutPlanOperations, SpecOperations):
    """
    Complete SolidWorks automation class
    
    Combines all operation mixins:
    - Base: Connection, document access, utilities
    - Documents: Create, open, save, close documents
    - Sketches: Create sketches, draw 2D geometry
    - Features: Extrude, cut, fillet, chamfer
    
    Example:
        sw = SolidWorksAutomation()
        sw.connect()
        sw.create_new_part()
        sw.create_sketch("Front")
        sw.draw_circle(0, 0, 25)
        sw.extrude_sketch(10)
        sw.save_document("C:/Parts/MyPart.sldprt")
    """
    pass


__all__ = [
    "SolidWorksAutomation",
    "DocumentOperations",
    "SketchOperations", 
    "FeatureOperations",
]
