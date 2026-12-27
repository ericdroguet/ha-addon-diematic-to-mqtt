#!/usr/bin/env python
# -*- coding: utf-8 -*-

import threading,queue
import logging, logging.config
import DDModbus
import time,datetime,pytz
from enum import IntEnum
from Diematic import Diematic,DDREGISTER
from advanced_settings import AdvancedProbe
from outdoor_frost import OutdoorFrost
from ecs_priority import EcsPriority

#definition for state machine used for modBus data exchange
from circuit_c_commands import CircuitCommands, REGISTERS


class DDModBusStatus(IntEnum):
	INIT=0;
	SLAVE=1;
	MASTER=2;

#This class allow to read/write parameters to Diematic3 regulator with the helo of a RS485/TCPIP converter
#refresh of attributes From regulator is done roughly every minute
#update request to the regulator are done within 10 s and trigger a whole read refresh
class Diematic3Panel(Diematic):
	def __init__(self,ip,port,regulatorAddress,interfaceAddress,boilerTimezone='',syncTime=False):
		
		#state machine initialisation
		self.busStatus=DDModBusStatus.INIT;
		self.advanced_probe = AdvancedProbe()
		self.outdoor_frost = OutdoorFrost()
		self.ecs_priority = EcsPriority()
		self.last_complete_read_at = None
		self.circuit_commands = CircuitCommands(trial_path="/data/circuit_c_trial.json")
		self.verified_circuit_c = False
		
		super().__init__(ip,port,regulatorAddress,0,boilerTimezone,syncTime)

	def request_valve_band(self, payload):
		try:
			value = float(payload)
		except (ValueError, TypeError, OverflowError):
			self.logger.warning('Bande V3V: invalid MQTT payload')
			return
		if not 4 <= value <= 16 or not value.is_integer() or not self.availability or not self.advanced_probe.can_write_band():
			self.logger.warning('Bande V3V: rejected value or unavailable readback')
			return
		self.advanced_probe.band_queued_at = time.monotonic()
		self.regUpdateRequest.put(DDModbus.RegisterSet(266, [int(value * 10)]))

	def request_room_influence(self, payload):
		if not self.availability or not self.advanced_probe.queue_influence(payload, self.logger):
			self.logger.warning('Influence C: rejected value or unavailable readback')

	def request_boiler_max_temp(self, payload):
		try:
			value = float(payload)
		except (ValueError, TypeError, OverflowError):
			self.logger.warning('Maximum chaudière: invalid MQTT payload')
			return
		if not 70 <= value <= 80 or not value.is_integer() or not self.availability or not self.advanced_probe.can_write_max():
			self.logger.warning('Maximum chaudière: rejected value or unavailable readback')
			return
		self.regUpdateRequest.put(DDModbus.RegisterSet(678, [int(value * 10)]))

#this property is used to get register values from the regulator Diematic3
	def refreshRegisters(self):
		# Stage the read. A failed later block must not mix new native words into
		# a published snapshot carrying the previous successful scan's time.
		scan = {}
		self.circuit_scan_complete = False
		#update registers 1->63
		reg=self.modBusInterface.masterReadAnalog(self.regulatorAddress,1,63);
		if getattr(self, "verified_circuit_c", False) and isinstance(reg, dict):
			self.circuit_commands.observe_native_read(reg)
		if (reg is not None and all(i in reg for i in range(1,64))):
			scan.update(reg);
		else:
			return(False);
		#update registers 64->127
		reg=self.modBusInterface.masterReadAnalog(self.regulatorAddress,64,64);
		if (reg is not None and all(i in reg for i in range(64,128))):
			scan.update(reg);
		else:
			return(False);
			
		#update registers 128->191
		#reg=self.modBusInterface.masterReadAnalog(self.regulatorAddress,128,64);
		#if (reg is not None):
		#	scan.update(reg);
		#else:
		#	return(False);
			
		#update registers 191->255
		#reg=self.modBusInterface.masterReadAnalog(self.regulatorAddress,192,64);
		#if (reg is not None):
		#	scan.update(reg);
		#else:
		#	return(False);
			
		#update registers 384->447
		reg=self.modBusInterface.masterReadAnalog(self.regulatorAddress,384,64);
		if (reg is not None and all(i in reg for i in range(384,448))):
			scan.update(reg);
		else:
			return(False);
		#update registers 448->470
		reg=self.modBusInterface.masterReadAnalog(self.regulatorAddress,448,23);	
		if (reg is not None and all(i in reg for i in range(448,471))):
			scan.update(reg);
		else:
			return(False);
		
		#display register table on standard output
		#regLine="";
		#for index in range(256):
		#	try:
		#		regLine+='{:04X}'.format(self.registers[index])+' '
		#	except KeyError:
		#		regLine+='---- ';
				
		#	if (index % 16)==15:
		#		regLine= '{:01X}'.format(index >>4)+'0: '+regLine
		#		print(regLine);
		#		regLine='';

		#print('==========================================')
		self.registers.update(scan)
		if hasattr(self, "outdoor_frost"):
			self.outdoor_frost.observe(scan, self.logger)
		self.last_complete_read_at = time.time()
		self.circuit_scan_complete = True
		self.ecs_priority.observe_poll(self.registers, self.last_complete_read_at)
		if getattr(self, "verified_circuit_c", False):
			self.circuit_commands.observe_complete_scan(self.registers, self.last_complete_read_at)
		return(True);


#this property is used by the Modbus loop to set register dedicated to Mode A and hotwater mode (in case of no usage of B area)		
	def modeAUpdate(self):
		#if mode A register update request is pending
		if (not(self.zoneAModeUpdateRequest.empty()) or (not(self.hotWaterModeUpdateRequest.empty()) and (self.zoneBMode is None))):
			#get current mode
			currentMode=self.modBusInterface.masterReadAnalog(self.regulatorAddress,DDREGISTER.MODE_A.value,1);
			#in case of success
			if (currentMode):
				mode=currentMode[DDREGISTER.MODE_A];
				self.logger.info('Mode A current value :'+str(mode));
				
				#update mode with mode requests					
				if (not(self.zoneAModeUpdateRequest.empty())):
					mode= (mode & 0x50) | self.zoneAModeUpdateRequest.get();
					
				if (not(self.hotWaterModeUpdateRequest.empty()) and (self.zoneBMode is None)):
					mode= (mode & 0x2F) | self.hotWaterModeUpdateRequest.get();

				self.logger.info('Mode A next value :'+str(mode));
				#specific case for antiice request
				#following write procedure is an empirical solution to have remote control refresh while updating mode
				if (mode==1):
					#set antiice day number to 1
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.NB_JOUR_ANTIGEL.value,[1]);
					time.sleep(0.5);
					#set antiice day number to 0
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.NB_JOUR_ANTIGEL.value,[0]);
					#set mode A number to requested value
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.MODE_A.value,[mode]);

				#general case
				#following write procedure is an empirical solution to have remote control refresh while updating mode
				else:
					#set mode A
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.MODE_A.value,[mode]);
					#set antiice day number to 1
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.NB_JOUR_ANTIGEL.value,[1]);
					#set mode A again
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.MODE_A.value,[mode]);
					time.sleep(0.5);
					#set mode A again
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.MODE_A.value,[mode]);
					#set antiice day number to 0
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.NB_JOUR_ANTIGEL.value,[0]);
			
				#request register refresh
				self.refreshRequest=True;

#this property is used by the Modbus loop to set register dedicated to Mode B and hotwater mode (in case of usage of B area)					
	def modeBUpdate(self):
		#if mode B register update request is pending
		if (not(self.zoneBModeUpdateRequest.empty()) or (not(self.hotWaterModeUpdateRequest.empty()) and (self.zoneBMode))):
			#get current mode
			currentMode=self.modBusInterface.masterReadAnalog(self.regulatorAddress,DDREGISTER.MODE_B.value,1);
			#in case of success
			if (currentMode):
				mode=currentMode[DDREGISTER.MODE_B];
				self.logger.info('Mode B current value :'+str(mode));
				
				#update mode with mode requests					
				if (not(self.zoneBModeUpdateRequest.empty())):
					mode= (mode & 0x50) | self.zoneBModeUpdateRequest.get();
					
				if (not(self.hotWaterModeUpdateRequest.empty()) and (self.zoneBMode)):
					mode= (mode & 0x2F) | self.hotWaterModeUpdateRequest.get();

				self.logger.info('Mode B next value :'+str(mode));
				#specific case for antiice request
				#following write procedure is an empirical solution to have remote control refresh while updating mode
				if (mode==1):
					#set antiice day number to 1
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.NB_JOUR_ANTIGEL.value,[1]);
					time.sleep(0.5);
					#set antiice day number to 0
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.NB_JOUR_ANTIGEL.value,[0]);
					#set mode B number to requested value
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.MODE_B.value,[mode]);

				#general case
				#following write procedure is an empirical solution to have remote control refresh while updating mode
				else:
					#set mode B
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.MODE_B.value,[mode]);
					#set antiice day number to 1
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.NB_JOUR_ANTIGEL.value,[1]);
					#set mode B again
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.MODE_B.value,[mode]);
					time.sleep(0.5);
					#set mode B again
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.MODE_B.value,[mode]);
					#set antiice day number to 0
					self.modBusInterface.masterWriteAnalog(self.regulatorAddress,DDREGISTER.NB_JOUR_ANTIGEL.value,[0]);
			
				#request refresh
				self.refreshRequest=True;					

#this property is used by the Modbus loop to set the Mode C register
	@Diematic.zoneCMode.setter
	def zoneCMode(self, value):
		if (getattr(self, "verified_circuit_c", False)
				and value in ("AUTO", "TEMP JOUR", "TEMP NUIT", "PERM JOUR", "PERM NUIT", "ANTIGEL")):
			self.circuit_commands.manual_mode()
		Diematic.zoneCMode.fset(self, value)

	def modeCUpdate(self):
		#Keep pending requests until a valid register read succeeds.
		if self.zoneCModeUpdateRequest.empty():
			return

		if getattr(self, "verified_circuit_c", False):
			self.circuit_commands.manual_mode()
		currentMode = self.modBusInterface.masterReadAnalog(
			self.regulatorAddress, DDREGISTER.MODE_C.value, 1
		)
		if not currentMode or DDREGISTER.MODE_C not in currentMode:
			return

		previousMode = currentMode[DDREGISTER.MODE_C]
		requestedMode = self.zoneCModeUpdateRequest.get()
		#Preserve high bits, as the mode A/B setters do.
		mode = (previousMode & 0x50) | requestedMode
		self.logger.info('Mode C current value :' + str(previousMode))
		self.logger.info('Mode C next value :' + str(mode))

		#Same remote-control refresh procedure as modes A and B.
		if mode == 1:
			self.modBusInterface.masterWriteAnalog(self.regulatorAddress, DDREGISTER.NB_JOUR_ANTIGEL.value, [1])
			time.sleep(0.5)
			self.modBusInterface.masterWriteAnalog(self.regulatorAddress, DDREGISTER.NB_JOUR_ANTIGEL.value, [0])
			self.modBusInterface.masterWriteAnalog(self.regulatorAddress, DDREGISTER.MODE_C.value, [mode])
		else:
			self.modBusInterface.masterWriteAnalog(self.regulatorAddress, DDREGISTER.MODE_C.value, [mode])
			self.modBusInterface.masterWriteAnalog(self.regulatorAddress, DDREGISTER.NB_JOUR_ANTIGEL.value, [1])
			self.modBusInterface.masterWriteAnalog(self.regulatorAddress, DDREGISTER.MODE_C.value, [mode])
			time.sleep(0.5)
			self.modBusInterface.masterWriteAnalog(self.regulatorAddress, DDREGISTER.MODE_C.value, [mode])
			self.modBusInterface.masterWriteAnalog(self.regulatorAddress, DDREGISTER.NB_JOUR_ANTIGEL.value, [0])

		self.refreshRequest = True

#modbus loop, shall run in a specific thread. Allow to exchange register values with the Dielatic regulator
	def loop(self):
		#parameter validity duration in seconds after expiration of period
		#after this timeout, interface is reset
		VALIDITY_TIME=30
		try:
			self.masterSlaveSynchro=False 
			self.run=True;
			#reset timeout
			self.lastSynchroTimestamp=time.time();
			while self.run:
				#wait for a frame received
				frame=self.modBusInterface.slaveRx(self.interfaceAddress);

				#depending current bus mode	
				if (self.busStatus!=DDModBusStatus.SLAVE):
					if (frame):
						#switch mode to slave
						self.busStatus=DDModBusStatus.SLAVE;
						self.slaveTime=time.time();
						self.logger.debug('Bus status switched to SLAVE');
						
				elif (self.busStatus==DDModBusStatus.SLAVE):
					slaveModeDuration=time.time()-self.slaveTime;
					#if no frame have been received and slave happen during at least 5s
					if ((not frame) and (slaveModeDuration>5)):
						#switch mode to MASTER
						self.masterTime=time.time();
						self.busStatus=DDModBusStatus.MASTER;
						self.logger.debug('Bus status switched to MASTER after '+str(slaveModeDuration));
						
						#if the state wasn't still synchronised
						if (not self.masterSlaveSynchro):
							self.logger.info('ModBus Master Slave Synchro OK');
							self.masterSlaveSynchro=True;

						# Give a due restoration the start of the existing master window.
						ecs_priority_cycle = False
						if self.availability and self.ecs_priority.return_due():
							ecs_priority_cycle = self.ecs_priority.apply(self.modBusInterface, self.regulatorAddress, self.masterTime)
							if ecs_priority_cycle:
								self.refreshRequest = True

						#mode A register update if needed
						self.modeAUpdate();
						
						#mode B register update if needed
						self.modeBUpdate();
						
						#mode C register update if needed
						self.modeCUpdate();
								
						#while general register update request are pending and Master mode is started since less than 2s
						while (not(self.regUpdateRequest.empty()) and ((time.time()-self.masterTime) < 2)):
							regSet=self.regUpdateRequest.get(False)
							self.logger.debug('Write Request :'+str(regSet.address)+':'+str(regSet.data));
							for regime, address in REGISTERS.items():
								if regSet.address == address:
									self.circuit_commands.forget(regime)
							if regSet.address == 266:
								if not self.advanced_probe.write_band(self.modBusInterface, self.regulatorAddress, regSet.data, self.logger, self.masterTime):
									self.masterSlaveSynchro=False
								self.refreshRequest=True
								continue
							if regSet.address == 678:
								if not self.advanced_probe.can_write_max() or len(regSet.data) != 1 or regSet.data[0] not in range(700, 801, 10):
									self.logger.warning('Maximum chaudière: write rejected (invalid or stale register)')
									continue
								if self.advanced_probe.values[678][0] == regSet.data[0]:
									continue
								self.advanced_probe.verify_max(regSet.data[0])
							#write to Analog registers
							if ( not self.modBusInterface.masterWriteAnalog(self.regulatorAddress,regSet.address,regSet.data)):
								#And cancel Master Slave Synchro Flag in case of error

								self.logger.warning('ModBus Master Slave Synchro Error');
								self.masterSlaveSynchro=False;
							self.refreshRequest=True;
							
						
						if not ecs_priority_cycle and self.availability and self.regUpdateRequest.empty():
							ecs_priority_cycle = self.ecs_priority.apply(self.modBusInterface, self.regulatorAddress, self.masterTime)
							if ecs_priority_cycle:
								self.refreshRequest = True

						circuit_cycle = False
						if (not ecs_priority_cycle and self.verified_circuit_c and self.availability and self.regUpdateRequest.empty()
							and self.zoneCModeUpdateRequest.empty() and time.time()-self.masterTime < 1):
							if self.circuit_commands.apply(self.modBusInterface, self.regulatorAddress, time.time()):
								circuit_cycle = True
								self.refreshRequest = True

						# Manual 9, 677 or 668 only after the existing ECS/C master-window work.
						if (not ecs_priority_cycle and not circuit_cycle and self.availability and self.regUpdateRequest.empty()
							and self.circuit_commands.trial.state in ("idle", "restored")
							and self.circuit_commands.pending is None and self.circuit_commands.owner is None
							and self.zoneCModeUpdateRequest.empty() and self.zoneAModeUpdateRequest.empty()
							and self.zoneBModeUpdateRequest.empty() and self.hotWaterModeUpdateRequest.empty()):
							if self.outdoor_frost.apply(self):
								self.refreshRequest = True
							elif self.advanced_probe.apply_minimum(self.modBusInterface, self.regulatorAddress, self.logger, self.masterTime):
								self.refreshRequest = True
							elif self.advanced_probe.apply_influence(self.modBusInterface, self.regulatorAddress, self.logger, self.masterTime):
								self.refreshRequest = True

						#update registers, todo condition for refresh launch
						if (((time.time()-self.lastSynchroTimestamp) > (self.refreshPeriod-5)) or self.refreshRequest):
							if (self.refreshRegisters()):
								self.lastSynchroTimestamp=time.time();
							
								#refresh regulator attribute
								self.advanced_probe.poll(self.modBusInterface, self.regulatorAddress, self.registers, self.logger, self.masterTime)
								self.refreshAttributes();
								
								#clear Flag
								self.refreshRequest=False;
								
								#check time drift
								now = datetime.datetime.now().astimezone();
								self.logger.debug('Now :' + str(now));
								self.logger.debug('Boiler :' + str(self.datetime));
								drift = (now - self.datetime).total_seconds();
								self.logger.debug('Drift :' + str(drift));
								
								#if drift is more than 60 s
								if (self.syncTime and abs(drift) >=60):
									self.overDriftCounter+=1;
									self.logger.debug('Drift Counter:' + str(self.overDriftCounter));
									# more than 6 successive times
									if (self.overDriftCounter >=6):
										#boiler time is set
										self.overDriftCounter=0;
										self.logger.critical('Sync Time: Set boiler time to :' + str(now));
										self.datetime=now;
								else:
									self.overDriftCounter=0;
									
							else:
								#Cancel Master Slave Synchro Flag in case of error
								self.advanced_probe.cancel_influence()
								self.advanced_probe.ab_diagnostic.invalidate()
								self.outdoor_frost.cancel()
								self.ecs_priority.invalidate()
								self.logger.warning('ModBus Master Slave Synchro Error');
								self.masterSlaveSynchro=False;
								
				if ((time.time()-self.lastSynchroTimestamp) > self.refreshPeriod + VALIDITY_TIME):
					#log
					self.logger.warning('Synchro timeout');
					self.advanced_probe.ab_diagnostic.invalidate()
					self.ecs_priority.invalidate()
					#init regulator register
					self.initAttributes();
					#publish values
					self.updateCallback();
					#reinit connection
					self.initConnection();
					self.refreshRequest=True;
					#reset timeout
					self.lastSynchroTimestamp=time.time();
					

			self.logger.critical('Modbus Thread stopped');
		except BaseException as exc:		
			self.logger.exception(exc)
