<?xml version="1.0" encoding="UTF-8"?>
<voe:VOEvent
  xmlns:voe="http://www.ivoa.net/xml/VOEvent/v2.0"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
  xsi:schemaLocation="http://www.ivoa.net/xml/VOEvent/v2.0 http://www.ivoa.net/xml/VOEvent/VOEvent-v2.0.xsd"
  role="observation"
  version="2.0"
  ivorn="ivo://org.svom/fsc#sb26112202_slewing">
  <Who>
    <AuthorIVORN>ivo://org.svom/fsc</AuthorIVORN>
    <Date>2026-11-22T22:53:45+00:00</Date>
    <Author>
      <title>SVOM French Science Center</title>
      <shortName>FSC</shortName>
      <contactName>Henri Louvin</contactName>
      <contactEmail>svom-contact@cea.fr</contactEmail>
    </Author>
  </Who>
  <What>
    <Param name="Packet_Type" value="204" ucd="meta.id"/>
    <Param name="Pkt_Ser_Num" value="1" ucd="meta.id"/>
    <Param name="Instrument" value="ECLAIRs" ucd="instr"/>
    <Group name="Svom_Identifiers">
      <Param name="Notice_Level" value="N1e" ucd="meta.id"/>
      <Param name="Burst_Id" value="sb26112202" ucd="meta.id"/>
      <Param name="Alert_Seq_T0" value="2026-11-22T22:46:55.087Z" ucd="time.start"/>
    </Group>
    <Group name="Detection_Info">
      <Param name="SNR" value="22.45" unit="sigma" ucd="stat.snr"/>
      <Param name="Timescale" value="5.1" unit="s" ucd="time.interval"/>
      <Param name="Time_Window_Start" value="2026-11-22T22:46:52.607Z" ucd="time.start"/>
      <Param name="Time_Window_End" value="2026-11-22T22:46:57.707Z" ucd="time.end"/>
      <Param name="Lower_Energy_Bound" value="8" unit="keV" ucd="em.energy"/>
      <Param name="Upper_Energy_Bound" value="120" unit="keV" ucd="em.energy"/>
      <Param name="Trigger_Type" value="CRT" ucd="instr.param"/>
    </Group>
    <Group name="Target_Info">
      <Param name="Galactic_Lon" value="333.25" unit="deg" ucd="pos.galactic.lon"/>
      <Param name="Galactic_Lat" value="-76.15" unit="deg" ucd="pos.galactic.lat"/>
      <Param name="Moon_Angle" value="63.46" unit="deg" ucd="pos.angdistance"/>
      <Param name="Sun_Angle" value="102.23" unit="deg" ucd="pos.angdistance"/>
    </Group>
    <Group name="Satellite_Info">
      <Param name="Slew_Status" value="accepted" ucd="meta.code.status"/>
      <Param name="Attitude_Ra" value="25.94" unit="deg" ucd="instr.param"/>
      <Param name="Attitude_Dec" value="-6.04" unit="deg" ucd="instr.param"/>
      <Param name="Attitude_Roll" value="130.51" unit="deg" ucd="instr.param"/>
      <Param name="Sat_Longitude" value="-60.31" unit="deg" ucd="pos.earth.lon"/>
      <Param name="Sat_Latitude" value="15.81" unit="deg" ucd="pos.earth.lat"/>
      <Param name="Sat_Altitude" value="613.62" unit="km" ucd="pos.earth.altitude"/>
    </Group>
  </What>
  <WhereWhen>
    <ObsDataLocation>
      <ObservatoryLocation id="GEOLEO"/>
      <ObservationLocation>
        <AstroCoordSystem id="UTC-ICRS-GEO"/>
        <AstroCoords coord_system_id="UTC-ICRS-GEO">
          <Time unit="s">
            <TimeInstant>
              <ISOTime>2026-11-22T22:46:52.607000</ISOTime>
            </TimeInstant>
          </Time>
          <Position2D unit="deg">
            <Name1>RA</Name1>
            <Name2>Dec</Name2>
            <Value2>
              <C1>3.9375</C1>
              <C2>-38.8029</C2>
            </Value2>
            <Error2Radius>0.0662</Error2Radius>
          </Position2D>
        </AstroCoords>
      </ObservationLocation>
    </ObsDataLocation>
  </WhereWhen>
  <How>
    <Description>N1e notice, data from ECLAIRs</Description>
    <Reference uri="https://www.svom.eu/en/telescope-eclairs-en/"/>
  </How>
  <Citations>
    <EventIVORN cite="followup">ivo://org.svom/fsc#sb26112202_grm-trigger</EventIVORN>
    <EventIVORN cite="followup">ivo://org.svom/fsc#sb26112202_eclairs-wakeup</EventIVORN>
  </Citations>
</voe:VOEvent>
