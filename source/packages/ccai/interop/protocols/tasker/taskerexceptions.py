
"""
    .. module:: taskerexceptions
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: taskerexceptions module.
    
    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2025, Code Craft AI LLC"
__credits__ = []


from ccai.errors.exceptions import ConfigurationError


class TaskerProtocolVersionError(ConfigurationError):
    """
        Raised when a tasker controller and a tasker node speak different versions of the tasker protocol.
        The controller and the nodes must be upgraded in lockstep, so a mismatch means the automation
        environment was deployed with incompatible package versions.
    """


class TaskingGroupAssertionError(AssertionError):
    """
        Represents an AssertionError that is raised in response to the validation of a
        collection of taskings
    """
